"""Technical screener with Wilder RSI, ATR, Bollinger, ADX, Beta, HV Percentile, and scoring."""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pandas as pd

from backend.data_provider import MarketDataProvider, get_market_data_provider

logger = logging.getLogger("omniquant.scanner")


def calculate_rsi(prices: pd.Series, periods: int = 14) -> pd.Series:
    """
    Wilder's smoothed Relative Strength Index (RSI) — matches TradingView/Zerodha.
    Handles flat series (50.0) and monotonic rallies/selloffs (100.0 / 0.0) without NaN.
    """
    s = prices.astype(float)
    delta = s.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta.clip(upper=0.0))

    avg_gain = gain.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()

    rsi = pd.Series(np.nan, index=s.index, dtype=float)
    valid = avg_gain.notna() & avg_loss.notna()
    both_zero = valid & (avg_gain == 0.0) & (avg_loss == 0.0)
    loss_zero = valid & (avg_loss == 0.0) & (avg_gain > 0.0)
    normal = valid & (avg_loss > 0.0)

    rsi.loc[both_zero] = 50.0
    rsi.loc[loss_zero] = 100.0
    rs = avg_gain.loc[normal] / avg_loss.loc[normal]
    rsi.loc[normal] = 100.0 - (100.0 / (1.0 + rs))
    return rsi


def calculate_macd(
    prices: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Return (macd_line, signal_line, histogram)."""
    s = prices.astype(float)
    exp1 = s.ewm(span=fast, adjust=False).mean()
    exp2 = s.ewm(span=slow, adjust=False).mean()
    macd = exp1 - exp2
    signal_line = macd.ewm(span=signal, adjust=False).mean()
    return macd, signal_line, macd - signal_line


def calculate_bollinger_bands(
    prices: pd.Series,
    window: int = 20,
    num_std: float = 2.0,
) -> dict[str, float]:
    s = prices.astype(float)
    mid = s.rolling(window=window).mean()
    std = s.rolling(window=window).std(ddof=0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    last_close = float(s.iloc[-1])
    last_mid = float(mid.iloc[-1])
    last_upper = float(upper.iloc[-1])
    last_lower = float(lower.iloc[-1])
    band_span = last_upper - last_lower
    pct_b = (last_close - last_lower) / band_span if band_span > 1e-12 else 0.5
    bandwidth_pct = (band_span / last_mid) * 100.0 if last_mid > 1e-12 else 0.0
    return {
        "upper": last_upper,
        "middle": last_mid,
        "lower": last_lower,
        "pct_b": float(pct_b),
        "bandwidth_pct": float(bandwidth_pct),
    }


def calculate_atr(df: pd.DataFrame, periods: int = 14) -> float:
    """Wilder's Average True Range (ATR)."""
    if not {"High", "Low", "Close"}.issubset(df.columns) or len(df) < periods + 1:
        return 0.0
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_series = tr.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    val = float(atr_series.iloc[-1])
    return val if math.isfinite(val) else 0.0


def calculate_adx(df: pd.DataFrame, periods: int = 14) -> float:
    """Wilder's Average Directional Index (ADX) measuring trend strength (0-100)."""
    if not {"High", "Low", "Close"}.issubset(df.columns) or len(df) < periods * 2:
        return 20.0
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    close = df["Close"].astype(float)
    prev_close = close.shift(1)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)

    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    atr_safe = atr.replace(0.0, np.nan)

    plus_avg = plus_dm.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    minus_avg = minus_dm.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    plus_di = 100.0 * (plus_avg / atr_safe)
    minus_di = 100.0 * (minus_avg / atr_safe)
    di_sum = (plus_di + minus_di).replace(0.0, np.nan)
    dx = 100.0 * ((plus_di - minus_di).abs() / di_sum)
    dx = dx.fillna(0.0)
    adx = dx.ewm(alpha=1.0 / periods, min_periods=periods, adjust=False).mean()
    val = float(adx.iloc[-1])
    return val if math.isfinite(val) else 20.0


def calculate_hv_percentile(returns: pd.Series, window: int = 20, lookback: int = 252) -> float:
    """Percentile rank of current 20-day realized vol within trailing 252 trading days."""
    rolling_vol = returns.rolling(window=window).std() * math.sqrt(252.0)
    rolling_vol = rolling_vol.dropna().iloc[-lookback:]
    if len(rolling_vol) < 5:
        return 50.0
    cur = float(rolling_vol.iloc[-1])
    rank = float((rolling_vol <= cur).mean() * 100.0)
    return rank if math.isfinite(rank) else 50.0


def calculate_beta(asset_returns: pd.Series, benchmark_returns: pd.Series | None) -> float | None:
    if benchmark_returns is None or benchmark_returns.empty:
        return None
    aligned = pd.concat([asset_returns.rename("a"), benchmark_returns.rename("b")], axis=1).dropna()
    if len(aligned) < 30:
        return None
    var_b = float(aligned["b"].var(ddof=1))
    if var_b <= 1e-12:
        return None
    cov_ab = float(aligned["a"].cov(aligned["b"]))
    beta = cov_ab / var_b
    return round(beta, 3) if math.isfinite(beta) else None


def score_technical_regime(metrics: dict[str, Any]) -> dict[str, Any]:
    """
    Transparent multi-factor technical regime scoring (-100 to +100).
    Uses educational regime labels rather than imperative Buy/Sell investment advice.
    """
    price = float(metrics.get("current_price", 0.0))
    sma_20 = float(metrics.get("sma_20", price))
    sma_50 = float(metrics.get("sma_50", price))
    rsi = float(metrics.get("rsi_14", 50.0))
    default_hist = float(metrics.get("macd", 0.0)) - float(metrics.get("macd_signal", 0.0))
    macd_hist = float(metrics.get("macd_hist", default_hist))
    pct_b = float(metrics.get("bb_pct_b", 0.5))
    adx = float(metrics.get("adx_14", 20.0))
    vol_z = float(metrics.get("volume_zscore", 0.0))
    m1_ret = float(metrics.get("1_month_return", 0.0))
    hv_pct = float(metrics.get("hv_percentile", 50.0))

    # 1. Trend factor (-30 to +30)
    trend = 0.0
    if sma_50 > 0:
        trend += 15.0 if price > sma_50 else -15.0
    if sma_20 > 0:
        trend += 10.0 if price > sma_20 else -10.0
    trend += 5.0 if sma_20 >= sma_50 else -5.0

    # 2. Momentum factor (-30 to +30)
    momentum = 0.0
    momentum += 15.0 if macd_hist > 0 else (-15.0 if macd_hist < 0 else 0.0)
    momentum += max(-15.0, min(15.0, m1_ret * 150.0))

    # 3. Mean-reversion / Oscillator factor (-25 to +25)
    mean_rev = 0.0
    if rsi < 30:
        mean_rev += 20.0
    elif rsi < 45:
        mean_rev += 10.0
    elif rsi > 70:
        mean_rev -= 20.0
    elif rsi > 55:
        mean_rev -= 10.0

    if pct_b < 0.1:
        mean_rev += 5.0
    elif pct_b > 0.9:
        mean_rev -= 5.0

    # 4. Trend strength & Volume confirmation (-15 to +15)
    direction = 1.0 if (trend + momentum) >= 0 else -1.0
    volume_conf = max(-10.0, min(10.0, vol_z * 4.0)) * direction
    adx_bonus = (5.0 if adx >= 25 else (-2.0 if adx < 15 else 0.0)) * direction

    composite = max(-100.0, min(100.0, trend + momentum + mean_rev + volume_conf + adx_bonus))

    if composite >= 35:
        regime = "Bullish Momentum"
    elif composite >= 15:
        regime = "Constructive / Pullback Watch"
    elif composite <= -35:
        regime = "Bearish Pressure"
    elif composite <= -15:
        regime = "Cautious / Weakness"
    else:
        regime = "Neutral / Range-Bound"

    if hv_pct >= 75:
        vol_regime = "Elevated Volatility (Rich Premiums)"
    elif hv_pct <= 25:
        vol_regime = "Compressed Volatility (Lower Premiums)"
    else:
        vol_regime = "Normal Volatility"

    return {
        "composite_score": round(composite, 1),
        "regime_label": regime,
        "volatility_regime": vol_regime,
        "factors": {
            "trend": round(trend, 1),
            "momentum": round(momentum, 1),
            "mean_reversion": round(mean_rev, 1),
            "confirmation": round(volume_conf + adx_bonus, 1),
        },
    }


def _compute_ticker_metrics(
    requested_ticker: str,
    resolved_ticker: str,
    currency: str,
    df: pd.DataFrame,
    benchmark_returns: pd.Series | None,
    earnings_date: str | None,
    warnings: list[str],
) -> dict[str, Any]:
    close = df["Close"].astype(float)
    current_price = float(close.iloc[-1])
    returns = close.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
    volatility = float(returns.std(ddof=1) * math.sqrt(252.0)) if len(returns) > 1 else 0.0
    if not math.isfinite(volatility):
        volatility = 0.0

    sma_20 = float(close.rolling(window=min(20, len(close))).mean().iloc[-1])
    sma_50 = float(close.rolling(window=min(50, len(close))).mean().iloc[-1])

    rsi_series = calculate_rsi(close, periods=14)
    raw_rsi = rsi_series.iloc[-1]
    current_rsi = float(raw_rsi) if pd.notna(raw_rsi) and math.isfinite(float(raw_rsi)) else 50.0

    macd, signal_line, macd_hist = calculate_macd(close)
    current_macd = float(macd.iloc[-1])
    current_signal = float(signal_line.iloc[-1])
    current_hist = float(macd_hist.iloc[-1])

    # Exact 21 trading-day return requires iloc[-22] (21 intervals between t-21 and t)
    if len(close) >= 22:
        month_return = float((close.iloc[-1] / close.iloc[-22]) - 1.0)
    elif len(close) >= 2:
        month_return = float((close.iloc[-1] / close.iloc[0]) - 1.0)
    else:
        month_return = 0.0

    atr_14 = calculate_atr(df, periods=14)
    atr_pct = (atr_14 / current_price * 100.0) if current_price > 0 else 0.0
    bb = calculate_bollinger_bands(close, window=min(20, len(close)))
    adx_14 = calculate_adx(df, periods=14)
    hv_pct = calculate_hv_percentile(returns, window=20, lookback=252)

    # Volume Z-score (20-day)
    vol_z = 0.0
    if "Volume" in df.columns and len(df) >= 21:
        vol_s = df["Volume"].astype(float)
        vol_window = vol_s.iloc[-21:-1]
        v_std = float(vol_window.std(ddof=1))
        if v_std > 1e-6 and math.isfinite(v_std):
            vol_z = float((vol_s.iloc[-1] - vol_window.mean()) / v_std)

    # 52-week High / Low distances (up to 252 trading days)
    tail_52w = close.iloc[-252:]
    high_52w = float(tail_52w.max())
    low_52w = float(tail_52w.min())
    dist_high_pct = ((current_price / high_52w) - 1.0) * 100.0 if high_52w > 0 else 0.0
    dist_low_pct = ((current_price / low_52w) - 1.0) * 100.0 if low_52w > 0 else 0.0

    beta = calculate_beta(returns, benchmark_returns)

    # Earnings proximity warning (crucial before any options position due to IV crush)
    earnings_warning = None
    days_to_earnings = None
    if earnings_date:
        try:
            ed = datetime.strptime(earnings_date, "%Y-%m-%d").date()
            today = datetime.now(UTC).date()
            delta_days = (ed - today).days
            if 0 <= delta_days <= 45:
                days_to_earnings = delta_days
                if delta_days <= 14:
                    earnings_warning = (
                        f"Earnings expected in {delta_days} day(s) ({earnings_date}) "
                        "— elevated IV crush risk."
                    )
        except ValueError:
            pass

    metrics: dict[str, Any] = {
        "active_ticker": resolved_ticker,
        "current_price": current_price,
        "currency": currency,
        "volatility": volatility,
        "sma_50": sma_50,
        "sma_20": sma_20,
        "rsi_14": current_rsi,
        "macd": current_macd,
        "macd_signal": current_signal,
        "macd_hist": current_hist,
        "1_month_return": month_return,
        "atr_14": atr_14,
        "atr_pct": atr_pct,
        "bb_upper": bb["upper"],
        "bb_middle": bb["middle"],
        "bb_lower": bb["lower"],
        "bb_pct_b": bb["pct_b"],
        "bb_bandwidth_pct": bb["bandwidth_pct"],
        "adx_14": adx_14,
        "volume_zscore": vol_z,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "dist_52w_high_pct": dist_high_pct,
        "dist_52w_low_pct": dist_low_pct,
        "beta": beta,
        "hv_percentile": hv_pct,
        "earnings_date": earnings_date,
        "days_to_earnings": days_to_earnings,
        "earnings_warning": earnings_warning,
        "data_timestamp": df.index[-1].strftime("%Y-%m-%d"),
        "warnings": list(warnings),
    }
    metrics["scorecard"] = score_technical_regime(metrics)
    return metrics


def scan_market(
    tickers: list[str],
    prefer_nse: bool = False,
    provider: MarketDataProvider | None = None,
) -> dict[str, dict[str, Any]]:
    """
    Fetch ~1 year of historical OHLCV bars in parallel (no slow .info calls) and compute
    institutional technical indicators + multi-factor regime scorecards.
    """
    if not tickers:
        return {}

    prov = provider or get_market_data_provider()
    unique = list(dict.fromkeys(t.strip().upper() for t in tickers if t.strip()))
    histories, errors = prov.fetch_many(unique, lookback_days=260, prefer_nse=prefer_nse)
    for err in errors:
        logger.warning("Scanner fetch error: %s", err)

    # Fetch benchmark series (^NSEI for Indian stocks, SPY for US/global) once if needed
    need_in_bench = any(h.currency == "INR" for h in histories.values())
    need_us_bench = any(h.currency != "INR" for h in histories.values())
    bench_rets: dict[str, pd.Series | None] = {"INR": None, "USD": None}

    if need_in_bench:
        try:
            in_hist = prov.fetch_history("^NSEI", lookback_days=260)
            bench_rets["INR"] = in_hist.df["Close"].astype(float).pct_change().dropna()
        except Exception as exc:
            logger.debug("India benchmark fetch failed: %s", type(exc).__name__)
    if need_us_bench:
        try:
            us_hist = prov.fetch_history("SPY", lookback_days=260)
            bench_rets["USD"] = us_hist.df["Close"].astype(float).pct_change().dropna()
        except Exception as exc:
            logger.debug("US benchmark fetch failed: %s", type(exc).__name__)

    results: dict[str, dict[str, Any]] = {}
    for req_ticker, hist in histories.items():
        if hist.df.empty or len(hist.df) < 30:
            logger.warning("Insufficient history for %s (%d rows)", req_ticker, len(hist.df))
            continue
        bench = bench_rets["INR"] if hist.currency == "INR" else bench_rets["USD"]
        try:
            earnings_date = prov.fetch_earnings_date(hist.resolved_ticker)
        except Exception:
            earnings_date = None
        results[req_ticker] = _compute_ticker_metrics(
            requested_ticker=req_ticker,
            resolved_ticker=hist.resolved_ticker,
            currency=hist.currency,
            df=hist.df,
            benchmark_returns=bench,
            earnings_date=earnings_date,
            warnings=hist.warnings,
        )

    return results
