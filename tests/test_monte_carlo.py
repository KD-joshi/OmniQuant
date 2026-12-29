"""Quantitative verification tests for backend/monte_carlo.py."""

from __future__ import annotations

import math
import unittest

import numpy as np
import pandas as pd

from backend.data_provider import MarketDataProvider, TickerHistory
from backend.monte_carlo import (
    _simulate_from_prices,
    calculate_var,
    calculate_var_metrics,
    deduplicate_portfolio,
    ledoit_wolf_covariance,
    nearest_psd_cholesky,
    run_portfolio_analysis,
)


class _FakeProvider(MarketDataProvider):
    def __init__(self, histories: dict[str, TickerHistory], fx: pd.Series | None = None) -> None:
        self._histories = histories
        self._fx = fx if fx is not None else pd.Series(dtype=float)

    def fetch_history(
        self,
        ticker: str,
        lookback_days: int = 252,
        prefer_nse: bool = False,
    ) -> TickerHistory:
        return self._histories[ticker]

    def fetch_many(self, tickers: list[str], lookback_days: int = 252, prefer_nse: bool = False):
        found = {t: self._histories[t] for t in tickers if t in self._histories}
        missing = [t for t in tickers if t not in self._histories]
        return found, missing

    def fetch_fx_series(self, base: str, quote: str, lookback_days: int = 252) -> pd.Series:
        return self._fx

    def fetch_earnings_date(self, ticker: str) -> str | None:
        return None

    def fetch_option_chain(self, ticker: str, expiry: str | None = None):
        raise ValueError("Not available")


def _synthetic_prices(tickers: list[str], n_days: int = 260, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-01-02", periods=n_days)
    data = {}
    for i, t in enumerate(tickers):
        log_r = rng.normal(0.0004 + 0.0001 * i, 0.015 + 0.004 * i, size=n_days)
        data[t] = 100.0 * np.exp(np.cumsum(log_r))
    return pd.DataFrame(data, index=idx)


class TestMonteCarloEngine(unittest.TestCase):
    def test_single_asset_no_4d_crash(self) -> None:
        prices = _synthetic_prices(["AAPL"], n_days=120)
        res = _simulate_from_prices(
            prices=prices,
            tickers=["AAPL"],
            weights=np.array([1.0]),
            initial_investment=10_000.0,
            num_simulations=400,
            num_days=30,
            seed=42,
        )
        # Off-by-one fixed: 30 simulated days => 31 rows (day 0 .. day 30)
        self.assertEqual(len(res["mean_path"]), 31)
        self.assertAlmostEqual(res["mean_path"][0], 10_000.0)
        self.assertTrue(math.isfinite(res["var_loss"]))
        self.assertTrue(math.isfinite(res["cvar_loss"]))
        self.assertGreaterEqual(res["cvar_loss"], res["var_loss"] - 1e-6)

    def test_duplicate_tickers_deduplicate_and_sum(self) -> None:
        unique, weights, total = deduplicate_portfolio(
            ["AAPL", "AAPL", "MSFT"],
            ticker_amounts={"AAPL": 300.0, "aapl": 200.0, "MSFT": 500.0},
        )
        self.assertEqual(unique, ["AAPL", "MSFT"])
        self.assertAlmostEqual(total, 1000.0)
        np.testing.assert_allclose(weights, [0.5, 0.5])

    def test_rank_deficient_and_flat_covariance_psd_fallback(self) -> None:
        # More assets (15) than observations (8) + identical collinear columns + flat column
        rng = np.random.default_rng(1)
        raw = rng.normal(0, 0.01, size=(8, 13))
        dup = raw[:, :1]
        flat = np.zeros((8, 1))
        returns = np.hstack([raw, dup, flat])
        shrunk, alpha = ledoit_wolf_covariance(returns)
        self.assertEqual(shrunk.shape, (15, 15))
        self.assertTrue(0.0 <= alpha <= 1.0)
        L = nearest_psd_cholesky(shrunk)
        self.assertEqual(L.shape, (15, 15))
        self.assertTrue(np.all(np.isfinite(L)))

    def test_var_vs_floor_value_separation(self) -> None:
        sims = np.array([
            [1000.0, 1000.0, 1000.0, 1000.0, 1000.0],
            [700.0, 800.0, 900.0, 1100.0, 1300.0],
        ])
        m = calculate_var_metrics(sims, percentile=20.0, initial_investment=1000.0)
        self.assertAlmostEqual(m["floor_value"], 780.0)
        self.assertAlmostEqual(m["var_loss"], 220.0)
        self.assertAlmostEqual(calculate_var(sims, percentile=20.0), 220.0)
        self.assertGreaterEqual(m["cvar_loss"], m["var_loss"])

    def test_reproducible_seed_and_component_cvar_euler_sum(self) -> None:
        prices = _synthetic_prices(["A", "B", "C"], n_days=180)
        r1 = _simulate_from_prices(
            prices, ["A", "B", "C"], np.array([0.5, 0.3, 0.2]),
            initial_investment=100_000.0, num_simulations=1000, num_days=63, seed=12345,
        )
        r2 = _simulate_from_prices(
            prices, ["A", "B", "C"], np.array([0.5, 0.3, 0.2]),
            initial_investment=100_000.0, num_simulations=1000, num_days=63, seed=12345,
        )
        self.assertAlmostEqual(r1["expected_value"], r2["expected_value"], places=8)
        self.assertAlmostEqual(r1["var_loss"], r2["var_loss"], places=8)
        comp_sum = sum(row["component_cvar"] for row in r1["component_risk"])
        self.assertAlmostEqual(comp_sum, r1["cvar_loss"], places=4)

    def test_gbm_matches_closed_form_mean(self) -> None:
        # Construct deterministic log-return series with known exact mean & vol
        n_days = 252
        idx = pd.bdate_range("2024-01-01", periods=n_days + 1)
        alt = np.where(np.arange(n_days) % 2 == 0, 0.01, -0.009)  # mean = 0.0005/day
        series = 100.0 * np.exp(np.concatenate([[0.0], np.cumsum(alt)]))
        prices = pd.DataFrame({"X": series}, index=idx)
        log_r = np.log(prices["X"] / prices["X"].shift(1)).dropna()
        mu_d = float(log_r.mean())
        var_d = float(log_r.var(ddof=1))
        T = 252
        expected_closed = 10_000.0 * math.exp((mu_d + 0.5 * var_d) * T)

        res = _simulate_from_prices(
            prices, ["X"], np.array([1.0]),
            initial_investment=10_000.0, num_simulations=6000, num_days=T,
            model="gbm", drift_model="historical", antithetic=True, seed=99,
        )
        rel_err = abs(res["expected_value"] - expected_closed) / expected_closed
        msg = f"Simulated {res['expected_value']:.2f} vs closed {expected_closed:.2f}"
        self.assertLess(rel_err, 0.02, msg)

    def test_single_asset_buy_hold_equals_rebalanced(self) -> None:
        prices = _synthetic_prices(["ONLY"], n_days=150)
        bh = _simulate_from_prices(
            prices,
            ["ONLY"],
            np.array([1.0]),
            50_000.0,
            400,
            60,
            rebalance_mode="buy_and_hold",
            seed=77,
        )
        rb = _simulate_from_prices(
            prices,
            ["ONLY"],
            np.array([1.0]),
            50_000.0,
            400,
            60,
            rebalance_mode="rebalanced_daily",
            seed=77,
        )
        self.assertAlmostEqual(bh["expected_value"], rb["expected_value"], places=6)
        self.assertAlmostEqual(bh["var_loss"], rb["var_loss"], places=6)

    def test_student_t_and_bootstrap_models(self) -> None:
        prices = _synthetic_prices(["A", "B"], n_days=200)
        res_t = _simulate_from_prices(
            prices, ["A", "B"], np.array([0.6, 0.4]), 100_000.0, 1000, 126,
            model="student_t", student_t_df=4.0, seed=11,
        )
        res_b = _simulate_from_prices(
            prices, ["A", "B"], np.array([0.6, 0.4]), 100_000.0, 1000, 126,
            model="bootstrap", seed=11,
        )
        for res in (res_t, res_b):
            self.assertEqual(len(res["mean_path"]), 127)
            self.assertTrue(math.isfinite(res["cvar_loss"]))
            self.assertGreaterEqual(res["cvar_loss"], res["var_loss"] - 1e-6)
            self.assertEqual(len(res["stress_tests"]), 4)

    def test_mixed_currency_fx_normalization(self) -> None:
        idx = pd.bdate_range("2025-01-02", periods=100)
        inr_df = pd.DataFrame({"Close": np.linspace(1000.0, 1200.0, 100)}, index=idx)
        usd_df = pd.DataFrame({"Close": np.linspace(100.0, 120.0, 100)}, index=idx)
        fx = pd.Series(np.full(100, 84.0), index=idx)

        prov = _FakeProvider({
            "RELIANCE.NS": TickerHistory("RELIANCE.NS", "RELIANCE.NS", "INR", inr_df),
            "AAPL": TickerHistory("AAPL", "AAPL", "USD", usd_df),
        }, fx=fx)
        res = run_portfolio_analysis(
            tickers=["RELIANCE.NS", "AAPL"],
            initial_investment=100_000.0,
            currency="INR",
            num_simulations=200,
            num_days=20,
            seed=5,
            provider=prov,
        )
        self.assertIn("USD/INR", res["fx_rates_used"])
        self.assertAlmostEqual(res["fx_rates_used"]["USD/INR"], 84.0)


if __name__ == "__main__":
    unittest.main()
