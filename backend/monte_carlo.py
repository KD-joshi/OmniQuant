"""Institutional-grade Monte Carlo portfolio risk engine."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from backend.config import get_settings
from backend.data_provider import (
    MarketDataProvider,
    align_and_convert_prices,
    get_market_data_provider,
    is_crypto_ticker,
)


def deduplicate_portfolio(
    tickers: list[str],
    ticker_amounts: dict[str, float] | None = None,
) -> tuple[list[str], np.ndarray, float | None]:
    """Deduplicate ticker symbols and aggregate duplicate dollar/INR amounts."""
    if ticker_amounts:
        aggregated: dict[str, float] = {}
        for raw_t, amt in ticker_amounts.items():
            t = raw_t.strip().upper()
            if not t:
                continue
            val = float(amt)
            if val <= 0:
                raise ValueError(f"Allocation for '{t}' must be positive.")
            aggregated[t] = aggregated.get(t, 0.0) + val
        if not aggregated:
            raise ValueError("Must provide at least one positive ticker allocation.")
        unique = list(aggregated.keys())
        total = sum(aggregated.values())
        weights = np.array([aggregated[t] / total for t in unique], dtype=float)
        return unique, weights, float(total)

    unique = list(dict.fromkeys(t.strip().upper() for t in tickers if t.strip()))
    if not unique:
        raise ValueError("Must provide at least one valid ticker.")
    weights = np.full(len(unique), 1.0 / len(unique), dtype=float)
    return unique, weights, None


def ledoit_wolf_covariance(returns: np.ndarray) -> tuple[np.ndarray, float]:
    """
    Ledoit-Wolf (2004) analytical shrinkage toward scaled identity target F = mean_var * I.
    Handles N > T portfolios and noisy sample covariances without sklearn.
    Returns (shrunk_cov_matrix, shrinkage_intensity).
    """
    arr = np.asarray(returns, dtype=float)
    if arr.ndim == 1:
        arr = arr[:, np.newaxis]
    n_obs, n_assets = arr.shape
    if n_obs < 2:
        raise ValueError("Need at least 2 return observations to estimate covariance.")

    sample_cov = np.atleast_2d(np.cov(arr, rowvar=False, ddof=1))
    if n_assets == 1:
        return sample_cov, 0.0

    centered = arr - np.mean(arr, axis=0, keepdims=True)
    biased_cov = (centered.T @ centered) / n_obs
    mean_var = float(np.trace(biased_cov)) / n_assets
    target = mean_var * np.eye(n_assets)

    delta = float(np.sum((biased_cov - target) ** 2))
    if delta <= 1e-18:
        return 0.5 * (target + target.T), 1.0

    row_sq_norms = np.sum(centered ** 2, axis=1)
    pi_hat = float(np.mean(row_sq_norms ** 2) - np.sum(biased_cov ** 2))
    shrinkage = max(0.0, min(1.0, (pi_hat / n_obs) / delta))

    shrunk = (1.0 - shrinkage) * sample_cov + shrinkage * target
    shrunk = 0.5 * (shrunk + shrunk.T)
    return shrunk, float(shrinkage)


def nearest_psd_cholesky(cov_matrix: np.ndarray, min_eig: float = 1e-12) -> np.ndarray:
    """Compute Cholesky factor L of cov_matrix, projecting onto nearest PSD matrix if needed."""
    mat = np.atleast_2d(np.asarray(cov_matrix, dtype=float))
    sym = 0.5 * (mat + mat.T)
    try:
        return np.linalg.cholesky(sym)
    except np.linalg.LinAlgError:
        eigvals, eigvecs = np.linalg.eigh(sym)
        eigvals_clipped = np.clip(eigvals, min_eig, None)
        psd = (eigvecs * eigvals_clipped) @ eigvecs.T
        psd = 0.5 * (psd + psd.T)
        jitter = min_eig
        for _ in range(6):
            try:
                return np.linalg.cholesky(psd + jitter * np.eye(psd.shape[0]))
            except np.linalg.LinAlgError:
                jitter *= 10.0
        return np.linalg.cholesky(psd + 1e-6 * np.eye(psd.shape[0]))


def fetch_data(
    tickers: list[str],
    lookback_days: int = 252,
    base_currency: str = "USD",
    prefer_nse: bool = False,
    provider: MarketDataProvider | None = None,
) -> pd.DataFrame:
    """Backward-compatible helper returning aligned base-currency adjusted close prices."""
    prov = provider or get_market_data_provider()
    unique = list(dict.fromkeys(t.strip().upper() for t in tickers if t.strip()))
    histories, errors = prov.fetch_many(unique, lookback_days=lookback_days, prefer_nse=prefer_nse)
    if errors:
        raise ValueError(f"Could not fetch data for: {', '.join(errors)}")
    prices, _ = align_and_convert_prices(
        histories,
        base_currency=base_currency,
        provider=prov,
        lookback_days=lookback_days,
    )
    return prices


def _calibrate_drift(
    log_returns: np.ndarray,
    cov_daily: np.ndarray,
    drift_model: str,
    risk_free_rate: float,
    trading_days_per_year: int,
    has_crypto: bool,
) -> np.ndarray:
    """Return daily log-return drift vector aligned with selected drift assumption."""
    variances = np.diag(cov_daily)
    hist_log_mean = np.mean(log_returns, axis=0)

    if drift_model == "historical":
        return hist_log_mean

    if drift_model == "risk_free":
        return (risk_free_rate / trading_days_per_year) - 0.5 * variances

    # Default: shrinkage — damps 1-year outlier bull/bear regimes over multi-year horizons
    hist_arith_ann = (hist_log_mean + 0.5 * variances) * trading_days_per_year
    equity_risk_premium = 0.05 if has_crypto else 0.04
    prior_ann = risk_free_rate + equity_risk_premium
    shrunk_arith_ann = 0.5 * hist_arith_ann + 0.5 * prior_ann
    shrunk_arith_ann = np.clip(shrunk_arith_ann, -0.40, 0.60)
    return (shrunk_arith_ann / trading_days_per_year) - 0.5 * variances


def _sample_chunk_log_returns(
    model: str,
    rng: np.random.Generator,
    num_days: int,
    chunk_size: int,
    num_assets: int,
    L: np.ndarray,
    daily_drift: np.ndarray,
    hist_log_returns: np.ndarray,
    antithetic: bool,
    student_t_df: float,
    block_size: int = 5,
) -> np.ndarray:
    """Generate shape (num_days, num_assets, chunk_size) daily log returns."""
    if model == "bootstrap":
        n_hist = hist_log_returns.shape[0]
        eff_block = max(1, min(block_size, n_hist))
        n_blocks = math.ceil(num_days / eff_block)
        # Re-center historical returns to match the selected drift assumption
        centered = (
            hist_log_returns
            - np.mean(hist_log_returns, axis=0, keepdims=True)
            + daily_drift[None, :]
        )
        starts = rng.integers(0, n_hist, size=(n_blocks, chunk_size))
        offsets = np.arange(eff_block)[:, None, None]
        idx = (starts[None, :, :] + offsets) % n_hist  # (eff_block, n_blocks, chunk_size)
        idx = idx.transpose(1, 0, 2).reshape(n_blocks * eff_block, chunk_size)[:num_days]
        # Transpose (num_days, chunk_size, num_assets) -> (num_days, num_assets, chunk_size)
        return np.transpose(centered[idx], (0, 2, 1))

    if antithetic:
        half = (chunk_size + 1) // 2
        z_half = rng.standard_normal((num_days, num_assets, half))
        z = np.concatenate([z_half, -z_half], axis=2)[:, :, :chunk_size]
    else:
        z = rng.standard_normal((num_days, num_assets, chunk_size))

    if model == "student_t":
        nu = max(3.0, float(student_t_df))
        if antithetic:
            half = (chunk_size + 1) // 2
            chi_half = rng.chisquare(df=nu, size=(num_days, 1, half))
            chi = np.concatenate([chi_half, chi_half], axis=2)[:, :, :chunk_size]
        else:
            chi = rng.chisquare(df=nu, size=(num_days, 1, chunk_size))
        # Scale so marginal covariance matches Sigma exactly while preserving fat tails.
        t_scale = np.sqrt((nu - 2.0) / chi)
        z = z * t_scale

    shocks = np.einsum("ij,djk->dik", L, z)
    return daily_drift[None, :, None] + shocks


def _simulate_from_prices(
    prices: pd.DataFrame,
    tickers: list[str],
    weights: np.ndarray,
    initial_investment: float,
    num_simulations: int,
    num_days: int,
    model: str = "gbm",
    drift_model: str = "shrinkage",
    rebalance_mode: str = "buy_and_hold",
    var_percentile: float = 5.0,
    risk_free_rate: float = 0.0425,
    trading_days_per_year: int = 252,
    seed: int | None = None,
    antithetic: bool = True,
    student_t_df: float = 5.0,
    sample_count: int = 50,
    crypto_flags: list[bool] | None = None,
) -> dict[str, Any]:
    """Pure deterministic simulation engine operating on an aligned price DataFrame."""
    ordered_prices = prices[tickers].astype(float)
    log_returns_df = (
        np.log(ordered_prices / ordered_prices.shift(1))
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
    )
    if len(log_returns_df) < 3:
        raise ValueError("Not enough valid return observations to run simulation.")

    log_returns = log_returns_df.to_numpy(dtype=float)
    num_assets = len(tickers)
    w = np.asarray(weights, dtype=float)
    w = w / np.sum(w)

    cov_daily, shrinkage = ledoit_wolf_covariance(log_returns)
    L = nearest_psd_cholesky(cov_daily)
    has_crypto = any(crypto_flags) if crypto_flags else any(is_crypto_ticker(t) for t in tickers)
    daily_drift = _calibrate_drift(
        log_returns=log_returns,
        cov_daily=cov_daily,
        drift_model=drift_model,
        risk_free_rate=risk_free_rate,
        trading_days_per_year=trading_days_per_year,
        has_crypto=has_crypto,
    )

    if seed is None:
        seed = int(np.random.SeedSequence().entropy % (2**31 - 1))
    rng = np.random.default_rng(seed)

    # Chunk simulations to keep peak memory small even for 20k sims x 756 days x 25 assets
    raw_batch = max(200, min(2000, int(10_000_000 / max(1, num_days * num_assets))))
    batch_size = raw_batch if raw_batch % 2 == 0 else raw_batch + 1

    # Store full terminal portfolio & per-asset values + per-path max drawdown
    terminal_values = np.empty(num_simulations, dtype=float)
    terminal_asset_values = np.empty((num_assets, num_simulations), dtype=float)
    max_drawdowns = np.empty(num_simulations, dtype=float)

    # Store downsampled path grid only if huge? 757 x 20000 float64 = 121 MB, still OK to avoid;
    # Compute exact day-by-day percentiles cleanly by storing float32 paths capped sensibly
    # or storing full array for <= 5000 sims and reservoir/exact stats for larger runs.
    store_all_daily = (num_days + 1) * num_simulations <= 12_000_000
    all_port_paths: np.ndarray | None = (
        np.empty((num_days + 1, num_simulations), dtype=np.float32) if store_all_daily else None
    )
    sampled_paths = np.empty((num_days + 1, min(sample_count, num_simulations)), dtype=float)
    running_sum = np.zeros(num_days + 1, dtype=float)
    running_sum[0] = initial_investment * num_simulations

    offset = 0
    while offset < num_simulations:
        cur = min(batch_size, num_simulations - offset)
        # Keep pairs even within antithetic chunks when possible
        chunk_log_r = _sample_chunk_log_returns(
            model=model,
            rng=rng,
            num_days=num_days,
            chunk_size=cur,
            num_assets=num_assets,
            L=L,
            daily_drift=daily_drift,
            hist_log_returns=log_returns,
            antithetic=antithetic,
            student_t_df=student_t_df,
        )

        chunk_paths = np.empty((num_days + 1, cur), dtype=float)
        chunk_paths[0] = initial_investment

        if rebalance_mode == "buy_and_hold":
            cum_log = np.cumsum(chunk_log_r, axis=0)
            # Clip extreme log returns to prevent float64 overflow in pathological inputs
            cum_log = np.clip(cum_log, -50.0, 50.0)
            asset_vals = initial_investment * w[None, :, None] * np.exp(cum_log)
            chunk_paths[1:] = np.sum(asset_vals, axis=1)
            terminal_asset_values[:, offset:offset + cur] = asset_vals[-1]
        elif rebalance_mode == "rebalanced_daily":
            gross = np.exp(np.clip(chunk_log_r, -50.0, 50.0))
            port_gross = np.einsum("a,dak->dk", w, gross)
            chunk_paths[1:] = initial_investment * np.cumprod(port_gross, axis=0)
            # Under daily rebalancing, terminal asset values match target weights
            terminal_asset_values[:, offset:offset + cur] = w[:, None] * chunk_paths[-1][None, :]
        else:  # rebalanced_monthly (every 21 trading days)
            window = 21
            cur_total = np.full(cur, initial_investment, dtype=float)
            last_asset_vals = w[:, None] * cur_total[None, :]
            for start_d in range(0, num_days, window):
                end_d = min(start_d + window, num_days)
                sub_cum = np.clip(np.cumsum(chunk_log_r[start_d:end_d], axis=0), -50.0, 50.0)
                sub_assets = cur_total[None, None, :] * w[None, :, None] * np.exp(sub_cum)
                sub_port = np.sum(sub_assets, axis=1)
                chunk_paths[start_d + 1:end_d + 1] = sub_port
                cur_total = sub_port[-1]
                last_asset_vals = sub_assets[-1]
            terminal_asset_values[:, offset:offset + cur] = last_asset_vals

        terminal_values[offset:offset + cur] = chunk_paths[-1]
        peaks = np.maximum.accumulate(chunk_paths, axis=0)
        dd = np.where(peaks > 0, (peaks - chunk_paths) / peaks, 0.0)
        max_drawdowns[offset:offset + cur] = np.max(dd, axis=0)
        running_sum[1:] += np.sum(chunk_paths[1:], axis=1)

        if all_port_paths is not None:
            all_port_paths[:, offset:offset + cur] = chunk_paths.astype(np.float32)

        if offset < sampled_paths.shape[1]:
            take = min(cur, sampled_paths.shape[1] - offset)
            sampled_paths[:, offset:offset + take] = chunk_paths[:, :take]

        offset += cur

    # Exact or aggregated daily percentile bands
    mean_path = running_sum / num_simulations
    if all_port_paths is not None:
        worst_path = np.percentile(all_port_paths, var_percentile, axis=1).astype(float)
        median_path = np.percentile(all_port_paths, 50.0, axis=1).astype(float)
        best_path = np.percentile(all_port_paths, 100.0 - var_percentile, axis=1).astype(float)
    else:
        # Fallback if memory guard triggered (extremely large 20k x 756 run)
        worst_path = np.percentile(sampled_paths, var_percentile, axis=1).astype(float)
        median_path = np.percentile(sampled_paths, 50.0, axis=1).astype(float)
        best_path = np.percentile(sampled_paths, 100.0 - var_percentile, axis=1).astype(float)

    # Clear separation between Projected Floor Value and VaR Loss!
    expected_value = float(np.mean(terminal_values))
    median_value = float(np.median(terminal_values))
    floor_value = float(np.percentile(terminal_values, var_percentile))
    var_loss = float(initial_investment - floor_value)
    var_loss_pct = float((var_loss / initial_investment) * 100.0)

    tail_mask = terminal_values <= floor_value
    if not np.any(tail_mask):
        tail_mask[int(np.argmin(terminal_values))] = True
    cvar_value = float(np.mean(terminal_values[tail_mask]))
    cvar_loss = float(initial_investment - cvar_value)
    cvar_loss_pct = float((cvar_loss / initial_investment) * 100.0)

    prob_loss = float(np.mean(terminal_values < initial_investment) * 100.0)
    mc_std_error = float(np.std(terminal_values, ddof=1) / math.sqrt(num_simulations))
    expected_max_dd_pct = float(np.mean(max_drawdowns) * 100.0)

    # Portfolio annualized volatility, Sharpe & Sortino
    port_var_daily = float(w @ cov_daily @ w)
    ann_vol = float(math.sqrt(max(0.0, port_var_daily) * trading_days_per_year))
    horizon_years = num_days / trading_days_per_year
    ann_expected_return = (
        float((expected_value / initial_investment) ** (1.0 / horizon_years) - 1.0)
        if expected_value > 0 and horizon_years > 0
        else 0.0
    )
    sharpe_ratio = (
        float((ann_expected_return - risk_free_rate) / ann_vol) if ann_vol > 1e-12 else 0.0
    )

    hist_port_log = log_returns @ w
    mar_daily = risk_free_rate / trading_days_per_year
    downside_diff = np.minimum(0.0, hist_port_log - mar_daily)
    downside_dev_ann = float(math.sqrt(np.mean(downside_diff ** 2) * trading_days_per_year))
    sortino_ratio = (
        float((ann_expected_return - risk_free_rate) / downside_dev_ann)
        if downside_dev_ann > 1e-12
        else 0.0
    )

    # Component CVaR decomposition: sums EXACTLY to cvar_loss!
    asset_init = initial_investment * w
    tail_asset_losses = asset_init - np.mean(terminal_asset_values[:, tail_mask], axis=1)
    component_risk = []
    denom = cvar_loss if abs(cvar_loss) > 1e-9 else 1.0
    for i, t in enumerate(tickers):
        standalone_vol = float(math.sqrt(max(0.0, cov_daily[i, i]) * trading_days_per_year))
        comp_loss = float(tail_asset_losses[i])
        component_risk.append({
            "ticker": t,
            "weight_pct": float(w[i] * 100.0),
            "standalone_vol_pct": float(standalone_vol * 100.0),
            "component_cvar": comp_loss,
            "risk_contribution_pct": (
                float((comp_loss / denom) * 100.0) if cvar_loss > 0 else float(w[i] * 100.0)
            ),
        })

    # Correlation matrix from shrunk covariance
    std_vec = np.sqrt(np.maximum(np.diag(cov_daily), 1e-18))
    corr = cov_daily / np.outer(std_vec, std_vec)
    corr = np.clip(0.5 * (corr + corr.T), -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)

    # Terminal value histogram (24 bins)
    hist_counts, hist_edges = np.histogram(terminal_values, bins=24)
    histogram = {
        "counts": [int(c) for c in hist_counts],
        "edges": [float(e) for e in hist_edges],
    }

    # Hypothetical volatility-scaled historical stress tests
    stress_defs = [
        (
            "2008 Global Financial Crisis",
            -0.38,
            "Severe systemic equity drawdown (~18% baseline market vol).",
        ),
        (
            "COVID-19 Shock (Mar 2020)",
            -0.30,
            "Rapid liquidity crunch across global risk assets.",
        ),
        (
            "2022 Rate-Hike Selloff",
            -0.22,
            "Valuation compression under aggressive monetary tightening.",
        ),
        (
            "Flash Crash Scenario",
            -0.12,
            "Sudden short-term volatility spike and correlation convergence.",
        ),
    ]
    baseline_vol = 0.18
    stress_tests = []
    for name, base_shock, desc in stress_defs:
        asset_shocks = []
        for i, t in enumerate(tickers):
            sv = float(math.sqrt(max(0.0, cov_daily[i, i]) * trading_days_per_year))
            scale = max(0.5, min(2.2, sv / baseline_vol))
            if crypto_flags[i] if crypto_flags else is_crypto_ticker(t):
                scale = max(scale, 1.6)
            shock = max(-0.85, base_shock * scale)
            asset_shocks.append(shock)
        port_shock = float(w @ np.array(asset_shocks))
        stressed_val = float(initial_investment * (1.0 + port_shock))
        stress_tests.append({
            "scenario": name,
            "description": desc,
            "estimated_loss_pct": float(-port_shock * 100.0),
            "estimated_loss": float(initial_investment - stressed_val),
            "stressed_value": stressed_val,
        })

    return {
        "initial_investment": float(initial_investment),
        "expected_value": expected_value,
        "median_value": median_value,
        "floor_value": floor_value,
        # Deprecated alias preserved for API clarity (now documented as floor value, never VaR loss)
        "custom_var_value": floor_value,
        "var_loss": var_loss,
        "var_loss_pct": var_loss_pct,
        "cvar_value": cvar_value,
        "cvar_loss": cvar_loss,
        "cvar_loss_pct": cvar_loss_pct,
        "var_percentile_requested": float(var_percentile),
        "confidence_level": float(100.0 - var_percentile),
        "prob_loss_pct": prob_loss,
        "annualized_volatility_pct": float(ann_vol * 100.0),
        "annualized_expected_return_pct": float(ann_expected_return * 100.0),
        "sharpe_ratio": sharpe_ratio,
        "sortino_ratio": sortino_ratio,
        "expected_max_drawdown_pct": expected_max_dd_pct,
        "mc_std_error": mc_std_error,
        "shrinkage_intensity": shrinkage,
        "simulation_seed": int(seed),
        "model": model,
        "drift_model": drift_model,
        "rebalance_mode": rebalance_mode,
        "antithetic": bool(antithetic),
        "num_simulations": int(num_simulations),
        "num_days": int(num_days),
        "sampled_paths": sampled_paths.tolist(),
        "mean_path": mean_path.tolist(),
        "median_path": median_path.tolist(),
        "worst_path": worst_path.tolist(),
        "best_path": best_path.tolist(),
        "histogram": histogram,
        "component_risk": component_risk,
        "correlation_matrix": {
            "tickers": tickers,
            "values": corr.tolist(),
        },
        "stress_tests": stress_tests,
    }


def run_portfolio_analysis(
    tickers: list[str],
    initial_investment: float,
    num_simulations: int = 2000,
    num_days: int = 252,
    ticker_amounts: dict[str, float] | None = None,
    currency: str = "USD",
    var_percentile: float = 5.0,
    model: str = "gbm",
    drift_model: str = "shrinkage",
    rebalance_mode: str = "buy_and_hold",
    risk_free_rate: float | None = None,
    seed: int | None = None,
    antithetic: bool = True,
    student_t_df: float = 5.0,
    lookback_days: int = 252,
    prefer_nse: bool = False,
    provider: MarketDataProvider | None = None,
) -> dict[str, Any]:
    """End-to-end market data fetch + FX normalization + Monte Carlo risk analytics."""
    unique_tickers, weights, agg_total = deduplicate_portfolio(tickers, ticker_amounts)
    effective_investment = agg_total if agg_total is not None else float(initial_investment)
    if effective_investment <= 0:
        raise ValueError("Initial investment must be positive.")

    prov = provider or get_market_data_provider()
    histories, errors = prov.fetch_many(
        unique_tickers,
        lookback_days=lookback_days,
        prefer_nse=prefer_nse,
    )
    if errors:
        raise ValueError(f"Could not fetch data for: {', '.join(errors)}")

    prices, data_meta = align_and_convert_prices(
        histories=histories,
        base_currency=currency,
        provider=prov,
        lookback_days=lookback_days,
    )
    rf = (
        risk_free_rate
        if risk_free_rate is not None
        else get_settings().default_risk_free_rate(currency)
    )
    crypto_flags = [is_crypto_ticker(histories[t].resolved_ticker) for t in unique_tickers]

    result = _simulate_from_prices(
        prices=prices,
        tickers=unique_tickers,
        weights=weights,
        initial_investment=effective_investment,
        num_simulations=num_simulations,
        num_days=num_days,
        model=model,
        drift_model=drift_model,
        rebalance_mode=rebalance_mode,
        var_percentile=var_percentile,
        risk_free_rate=rf,
        trading_days_per_year=data_meta["trading_days_per_year"],
        seed=seed,
        antithetic=antithetic,
        student_t_df=student_t_df,
        crypto_flags=crypto_flags,
    )
    result["risk_free_rate_used"] = float(rf)
    result["tickers"] = unique_tickers
    result["data_timestamp"] = data_meta["data_timestamp"]
    result["lookback_observations"] = data_meta["lookback_observations"]
    result["trading_days_per_year"] = data_meta["trading_days_per_year"]
    result["currency_base"] = data_meta["currency_base"]
    result["fx_rates_used"] = data_meta["fx_rates_used"]
    result["resolved_tickers"] = data_meta["resolved_tickers"]
    result["ticker_currencies"] = data_meta["ticker_currencies"]
    result["warnings"] = data_meta["warnings"]
    return result


def run_simulation(
    tickers: list[str],
    initial_investment: float,
    num_simulations: int = 2000,
    num_days: int = 252,
    weights: list[float] | np.ndarray | None = None,
    seed: int | None = None,
    rebalance_mode: str = "buy_and_hold",
    model: str = "gbm",
    drift_model: str = "shrinkage",
    antithetic: bool = True,
) -> np.ndarray:
    """
    Backward-compatible path matrix helper returning shape (num_days + 1, num_simulations).
    Row 0 holds initial_investment; row -1 holds terminal portfolio value after `num_days`.
    """
    unique = list(dict.fromkeys(t.strip().upper() for t in tickers if t.strip()))
    if not unique:
        raise ValueError("Must provide at least one ticker.")
    prices = fetch_data(unique)
    if weights is None:
        w = np.full(len(unique), 1.0 / len(unique), dtype=float)
    else:
        w = np.asarray(weights, dtype=float)
        if w.shape[0] != len(unique):
            raise ValueError("Weights length must match unique tickers count.")
        w = w / np.sum(w)

    ordered = prices[unique].astype(float)
    log_r = (
        np.log(ordered / ordered.shift(1))
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
        .to_numpy(dtype=float)
    )
    cov_daily, _ = ledoit_wolf_covariance(log_r)
    L = nearest_psd_cholesky(cov_daily)
    has_crypto = any(is_crypto_ticker(t) for t in unique)
    daily_drift = _calibrate_drift(log_r, cov_daily, drift_model, 0.0425, 252, has_crypto)
    rng = np.random.default_rng(seed)

    chunk_log_r = _sample_chunk_log_returns(
        model=model,
        rng=rng,
        num_days=num_days,
        chunk_size=num_simulations,
        num_assets=len(unique),
        L=L,
        daily_drift=daily_drift,
        hist_log_returns=log_r,
        antithetic=antithetic,
        student_t_df=5.0,
    )
    sims = np.empty((num_days + 1, num_simulations), dtype=float)
    sims[0] = initial_investment
    if rebalance_mode == "rebalanced_daily":
        gross = np.exp(np.clip(chunk_log_r, -50.0, 50.0))
        sims[1:] = initial_investment * np.cumprod(np.einsum("a,dak->dk", w, gross), axis=0)
    else:
        cum_log = np.clip(np.cumsum(chunk_log_r, axis=0), -50.0, 50.0)
        sims[1:] = np.sum(initial_investment * w[None, :, None] * np.exp(cum_log), axis=1)
    return sims


def calculate_var_metrics(
    portfolio_sims: np.ndarray,
    percentile: float = 5.0,
    initial_investment: float | None = None,
) -> dict[str, float]:
    """Compute clearly separated floor_value, var_loss, cvar_value, and cvar_loss."""
    v0 = float(initial_investment if initial_investment is not None else portfolio_sims[0, 0])
    final_values = np.asarray(portfolio_sims[-1, :], dtype=float)
    floor_value = float(np.percentile(final_values, percentile))
    var_loss = float(v0 - floor_value)
    tail = final_values[final_values <= floor_value]
    cvar_value = float(np.mean(tail)) if tail.size > 0 else floor_value
    cvar_loss = float(v0 - cvar_value)
    return {
        "initial_investment": v0,
        "floor_value": floor_value,
        "var_loss": var_loss,
        "var_loss_pct": (var_loss / v0) * 100.0 if v0 > 0 else 0.0,
        "cvar_value": cvar_value,
        "cvar_loss": cvar_loss,
        "cvar_loss_pct": (cvar_loss / v0) * 100.0 if v0 > 0 else 0.0,
    }


def calculate_var(portfolio_sims: np.ndarray, percentile: float = 5.0) -> float:
    """
    Return Value at Risk (VaR LOSS = V_0 - Q_alpha(V_T)), matching industry convention.
    Use `calculate_var_metrics()` when you also need the projected floor value.
    """
    return calculate_var_metrics(portfolio_sims, percentile=percentile)["var_loss"]
