"""Analytical & finite-difference tests for backend/options_pricing.py."""

from __future__ import annotations

import math
import unittest

from backend.options_pricing import (
    binomial_american_price,
    black_scholes_pricing,
    build_payoff_curves,
    calculate_greeks,
    evaluate_strategy,
    infer_option_style,
    preset_strategy_legs,
    probability_of_profit,
    solve_implied_volatility,
)


class TestOptionsPricing(unittest.TestCase):
    def test_put_call_parity_with_dividends(self) -> None:
        S, K, T, r, sigma, q = 100.0, 105.0, 0.75, 0.05, 0.25, 0.02
        c, p = black_scholes_pricing(S, K, T, r, sigma, q)
        lhs = c - p
        rhs = S * math.exp(-q * T) - K * math.exp(-r * T)
        self.assertAlmostEqual(lhs, rhs, places=8)

    def test_hull_textbook_benchmark(self) -> None:
        # Classic Hull example: S=42, K=40, T=0.5, r=0.10, sigma=0.20, q=0 => C~4.76, P~0.81
        c, p = black_scholes_pricing(42.0, 40.0, 0.5, 0.10, 0.20, 0.0)
        self.assertAlmostEqual(c, 4.7594, places=3)
        self.assertAlmostEqual(p, 0.8086, places=3)

    def test_greeks_match_central_finite_differences(self) -> None:
        S, K, T, r, sigma, q = 120.0, 115.0, 0.5, 0.06, 0.28, 0.015
        g = calculate_greeks(S, K, T, r, sigma, q)

        ds, dsig, dr, dt = 1e-3, 1e-4, 1e-4, 1e-5
        c_up, p_up = black_scholes_pricing(S + ds, K, T, r, sigma, q)
        c_dn, p_dn = black_scholes_pricing(S - ds, K, T, r, sigma, q)
        c0, p0 = black_scholes_pricing(S, K, T, r, sigma, q)

        self.assertAlmostEqual(g["call"]["delta"], (c_up - c_dn) / (2 * ds), places=5)
        self.assertAlmostEqual(g["put"]["delta"], (p_up - p_dn) / (2 * ds), places=5)
        self.assertAlmostEqual(g["call"]["gamma"], (c_up - 2 * c0 + c_dn) / (ds ** 2), places=4)

        c_su, _ = black_scholes_pricing(S, K, T, r, sigma + dsig, q)
        c_sd, _ = black_scholes_pricing(S, K, T, r, sigma - dsig, q)
        fd_vega = ((c_su - c_sd) / (2 * dsig)) / 100.0
        self.assertAlmostEqual(g["call"]["vega"], fd_vega, places=5)

        c_ru, p_ru = black_scholes_pricing(S, K, T, r + dr, sigma, q)
        c_rd, p_rd = black_scholes_pricing(S, K, T, r - dr, sigma, q)
        self.assertAlmostEqual(g["call"]["rho"], ((c_ru - c_rd) / (2 * dr)) / 100.0, places=5)
        self.assertAlmostEqual(g["put"]["rho"], ((p_ru - p_rd) / (2 * dr)) / 100.0, places=5)

        c_tm, p_tm = black_scholes_pricing(S, K, T - dt, r, sigma, q)
        self.assertAlmostEqual(g["call"]["theta"], (c_tm - c0) / (dt * 365.0), places=4)
        self.assertAlmostEqual(g["put"]["theta"], (p_tm - p0) / (dt * 365.0), places=4)

        # 2nd order Greeks
        gc_su = calculate_greeks(S, K, T, r, sigma + dsig, q)["call"]
        gc_sd = calculate_greeks(S, K, T, r, sigma - dsig, q)["call"]
        fd_vanna = ((gc_su["delta"] - gc_sd["delta"]) / (2 * dsig)) / 100.0
        fd_vomma = ((gc_su["vega"] - gc_sd["vega"]) / (2 * dsig)) / 100.0
        self.assertAlmostEqual(g["call"]["vanna"], fd_vanna, places=5)
        self.assertAlmostEqual(g["call"]["vomma"], fd_vomma, places=5)

        gc_tm = calculate_greeks(S, K, T - dt, r, sigma, q)["call"]
        gp_tm = calculate_greeks(S, K, T - dt, r, sigma, q)["put"]
        fd_c_charm = (gc_tm["delta"] - g["call"]["delta"]) / (dt * 365.0)
        fd_p_charm = (gp_tm["delta"] - g["put"]["delta"]) / (dt * 365.0)
        self.assertAlmostEqual(g["call"]["charm"], fd_c_charm, places=5)
        self.assertAlmostEqual(g["put"]["charm"], fd_p_charm, places=5)

    def test_edge_cases_no_nan_and_validation(self) -> None:
        # sigma=0
        c, p = black_scholes_pricing(100.0, 100.0, 30 / 365.0, 0.04, 0.0, 0.0)
        g = calculate_greeks(100.0, 100.0, 30 / 365.0, 0.04, 0.0, 0.0)
        self.assertTrue(math.isfinite(c) and math.isfinite(p))
        self.assertTrue(all(math.isfinite(v) for v in g["call"].values()))

        # T=0
        c0, p0 = black_scholes_pricing(110.0, 100.0, 0.0, 0.05, 0.2)
        self.assertAlmostEqual(c0, 10.0)
        self.assertAlmostEqual(p0, 0.0)

        # Invalid K/S/sigma
        with self.assertRaises(ValueError):
            black_scholes_pricing(100.0, -10.0, 0.5, 0.04, 0.2)
        with self.assertRaises(ValueError):
            black_scholes_pricing(0.0, 100.0, 0.5, 0.04, 0.2)
        with self.assertRaises(ValueError):
            black_scholes_pricing(100.0, 100.0, 0.5, 0.04, -0.1)

    def test_american_binomial_bounds(self) -> None:
        S, K, T, r, sigma = 100.0, 110.0, 0.5, 0.08, 0.25
        eu_c, eu_p = black_scholes_pricing(S, K, T, r, sigma, q=0.0)
        am_c = binomial_american_price(S, K, T, r, sigma, "call", q=0.0, steps=200)
        am_p = binomial_american_price(S, K, T, r, sigma, "put", q=0.0, steps=200)
        # Non-dividend American Call == European Call; American Put >= European Put
        self.assertAlmostEqual(am_c, eu_c, delta=0.08)
        self.assertGreaterEqual(am_p, eu_p - 1e-4)
        self.assertEqual(infer_option_style("RELIANCE.NS"), "european")
        self.assertEqual(infer_option_style("AAPL"), "american")

    def test_iv_solver_roundtrip_and_arbitrage_guard(self) -> None:
        S, K, T, r, sigma_true, q = 150.0, 155.0, 45 / 365.0, 0.045, 0.32, 0.01
        c, p = black_scholes_pricing(S, K, T, r, sigma_true, q)
        iv_c = solve_implied_volatility(c, S, K, T, r, "call", q, style="european")
        iv_p = solve_implied_volatility(p, S, K, T, r, "put", q, style="european")
        self.assertAlmostEqual(iv_c, sigma_true, places=4)
        self.assertAlmostEqual(iv_p, sigma_true, places=4)

        with self.assertRaises(ValueError):
            solve_implied_volatility(999.0, S, K, T, r, "call", q)

    def test_net_pnl_payoff_and_strategies(self) -> None:
        S, K, T, r, sigma = 100.0, 100.0, 30 / 365.0, 0.04, 0.25
        c, p = black_scholes_pricing(S, K, T, r, sigma)
        curves = build_payoff_curves(S, K, T, r, sigma, call_premium=c, put_premium=p)
        # At expiry, net P&L equals gross payoff minus premium
        self.assertAlmostEqual(curves["call_pnl_expiry"][0], curves["call_expiry"][0] - c, places=8)
        self.assertAlmostEqual(curves["put_pnl_expiry"][-1], curves["put_expiry"][-1] - p, places=8)

        pop = probability_of_profit(S, K, T, r, sigma, c, p)
        self.assertAlmostEqual(pop["call_breakeven"], K + c, places=6)
        self.assertTrue(0.0 <= pop["call_pop_pct"] <= 100.0)

        ic_legs = preset_strategy_legs("iron_condor", S)
        ic = evaluate_strategy(S, T, r, sigma, ic_legs)
        self.assertLess(ic["net_debit"], 0.0)  # Iron Condor is a net credit
        self.assertFalse(ic["unlimited_loss"])
        self.assertEqual(len(ic["breakevens"]), 2)

        bcs = evaluate_strategy(S, T, r, sigma, preset_strategy_legs("bull_call_spread", S))
        self.assertGreater(bcs["net_debit"], 0.0)
        self.assertFalse(bcs["unlimited_profit"])
        self.assertEqual(len(bcs["breakevens"]), 1)


if __name__ == "__main__":
    unittest.main()
