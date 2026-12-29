"""Derivatives engine: BSM, CRR American Binomial, IV solver, and multi-leg strategies."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.optimize import brentq
from scipy.stats import norm


def _validate_inputs(S: float, K: float, T: float, sigma: float) -> None:
    if not (math.isfinite(S) and S > 0):
        raise ValueError("Spot price S must be a finite positive number.")
    if not (math.isfinite(K) and K > 0):
        raise ValueError("Strike price K must be a finite positive number.")
    if not math.isfinite(T):
        raise ValueError("Time to expiry T must be finite.")
    if not (math.isfinite(sigma) and sigma >= 0):
        raise ValueError("Volatility sigma must be a finite non-negative number.")


def _d1_d2(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    q: float = 0.0,
) -> tuple[float, float]:
    sqrt_t = math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    return d1, d2


def infer_option_style(ticker: str) -> str:
    """NSE/BSE index and equity options are European; US single-stock options are American."""
    t = ticker.upper().strip()
    if t.endswith((".NS", ".BO")) or t.startswith("^"):
        return "european"
    return "american"


def black_scholes_pricing(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    q: float = 0.0,
) -> tuple[float, float]:
    """
    Calculate Black-Scholes-Merton European Call and Put prices with continuous dividend yield q.
    Handles T <= 0 and sigma == 0 safely without NaN/Inf.
    """
    _validate_inputs(S, K, T, sigma)
    if T <= 0:
        return float(max(0.0, S - K)), float(max(0.0, K - S))

    disc_q = math.exp(-q * T)
    disc_r = math.exp(-r * T)
    if sigma <= 1e-12:
        fwd_diff = S * disc_q - K * disc_r
        return float(max(0.0, fwd_diff)), float(max(0.0, -fwd_diff))

    d1, d2 = _d1_d2(S, K, T, r, sigma, q)
    call_price = S * disc_q * float(norm.cdf(d1)) - K * disc_r * float(norm.cdf(d2))
    put_price = K * disc_r * float(norm.cdf(-d2)) - S * disc_q * float(norm.cdf(-d1))
    return float(max(0.0, call_price)), float(max(0.0, put_price))


def calculate_greeks(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    q: float = 0.0,
) -> dict[str, dict[str, float]]:
    """
    Calculate 1st- and 2nd-order Black-Scholes-Merton Greeks for Call and Put options.

    Units:
      - delta: dV / dS
      - gamma: d2V / dS2
      - theta: dV / d(calendar day)
      - vega:  dV per +1% (+0.01) implied volatility
      - rho:   dV per +1% (+0.01) interest rate
      - vanna: dDelta per +1% (+0.01) implied volatility
      - vomma: dVega (per 1% vol) per +1% (+0.01) implied volatility
      - charm: Delta decay per passing calendar day (-dDelta / dT / 365)
    """
    _validate_inputs(S, K, T, sigma)
    zero_greeks = {
        "delta": 0.0,
        "gamma": 0.0,
        "theta": 0.0,
        "vega": 0.0,
        "rho": 0.0,
        "vanna": 0.0,
        "vomma": 0.0,
        "charm": 0.0,
    }
    if T <= 0:
        call_d = 1.0 if S > K else (0.5 if S == K else 0.0)
        put_d = call_d - 1.0
        return {
            "call": {**zero_greeks, "delta": call_d},
            "put": {**zero_greeks, "delta": put_d},
        }

    disc_q = math.exp(-q * T)
    disc_r = math.exp(-r * T)
    if sigma <= 1e-12:
        itm_call = S * disc_q > K * disc_r
        call_delta = disc_q if itm_call else 0.0
        put_delta = 0.0 if itm_call else -disc_q
        call_rho = (K * T * disc_r / 100.0) if itm_call else 0.0
        put_rho = 0.0 if itm_call else (-K * T * disc_r / 100.0)
        call_theta = ((q * S * disc_q - r * K * disc_r) / 365.0) if itm_call else 0.0
        put_theta = 0.0 if itm_call else ((r * K * disc_r - q * S * disc_q) / 365.0)
        return {
            "call": {**zero_greeks, "delta": call_delta, "theta": call_theta, "rho": call_rho},
            "put": {**zero_greeks, "delta": put_delta, "theta": put_theta, "rho": put_rho},
        }

    sqrt_t = math.sqrt(T)
    d1, d2 = _d1_d2(S, K, T, r, sigma, q)
    nd1 = float(norm.cdf(d1))
    nd2 = float(norm.cdf(d2))
    nmd1 = float(norm.cdf(-d1))
    nmd2 = float(norm.cdf(-d2))
    pdf_d1 = float(norm.pdf(d1))

    call_delta = disc_q * nd1
    put_delta = call_delta - disc_q
    gamma = (disc_q * pdf_d1) / (S * sigma * sqrt_t)
    vega_raw = S * disc_q * pdf_d1 * sqrt_t
    vega = vega_raw / 100.0

    decay_term = -(S * disc_q * pdf_d1 * sigma) / (2.0 * sqrt_t)
    call_theta = (decay_term - r * K * disc_r * nd2 + q * S * disc_q * nd1) / 365.0
    put_theta = (decay_term + r * K * disc_r * nmd2 - q * S * disc_q * nmd1) / 365.0

    call_rho = (K * T * disc_r * nd2) / 100.0
    put_rho = (-K * T * disc_r * nmd2) / 100.0

    # 2nd-order Greeks
    vanna = (-disc_q * pdf_d1 * d2 / sigma) / 100.0
    vomma = (vega * d1 * d2 / sigma) / 100.0
    common_charm = (
        disc_q
        * pdf_d1
        * (2.0 * (r - q) * T - d2 * sigma * sqrt_t)
        / (2.0 * T * sigma * sqrt_t)
    )
    # Change in Delta per passing calendar day (-dDelta / dT / 365)
    call_charm = (q * disc_q * nd1 - common_charm) / 365.0
    put_charm = (-q * disc_q * nmd1 - common_charm) / 365.0

    return {
        "call": {
            "delta": float(call_delta),
            "gamma": float(gamma),
            "theta": float(call_theta),
            "vega": float(vega),
            "rho": float(call_rho),
            "vanna": float(vanna),
            "vomma": float(vomma),
            "charm": float(call_charm),
        },
        "put": {
            "delta": float(put_delta),
            "gamma": float(gamma),
            "theta": float(put_theta),
            "vega": float(vega),
            "rho": float(put_rho),
            "vanna": float(vanna),
            "vomma": float(vomma),
            "charm": float(put_charm),
        },
    }


def binomial_american_price(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    option_type: str = "put",
    q: float = 0.0,
    steps: int = 200,
) -> float:
    """Cox-Ross-Rubinstein (CRR) binomial tree price for American Call/Put options."""
    _validate_inputs(S, K, T, sigma)
    opt = option_type.lower().strip()
    if opt not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'.")

    if T <= 0:
        return float(max(0.0, S - K) if opt == "call" else max(0.0, K - S))
    if sigma <= 1e-12:
        eu_c, eu_p = black_scholes_pricing(S, K, T, r, sigma, q)
        if opt == "call":
            return float(max(S - K, eu_c))
        return float(max(K - S, eu_p))

    n = max(20, int(steps))
    dt = T / n
    # Ensure risk-neutral probability p stays strictly inside (0, 1)
    min_dt_denom = abs(r - q) / max(sigma, 1e-6)
    if min_dt_denom * math.sqrt(dt) >= 0.99:
        n = min(1000, max(n, int((min_dt_denom * 1.2) ** 2 * T) + 10))
        dt = T / n

    u = math.exp(sigma * math.sqrt(dt))
    d = 1.0 / u
    disc = math.exp(-r * dt)
    growth = math.exp((r - q) * dt)
    p = (growth - d) / (u - d)
    p = max(1e-12, min(1.0 - 1e-12, p))
    one_minus_p = 1.0 - p

    j = np.arange(n + 1, dtype=float)
    stock = S * (u ** (n - j)) * (d ** j)
    values = np.maximum(0.0, stock - K) if opt == "call" else np.maximum(0.0, K - stock)

    for _step in range(n - 1, -1, -1):
        values = disc * (p * values[:-1] + one_minus_p * values[1:])
        stock = stock[:-1] / u
        intrinsic = np.maximum(0.0, stock - K) if opt == "call" else np.maximum(0.0, K - stock)
        values = np.maximum(values, intrinsic)

    return float(values[0])


def binomial_american_greeks(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    option_type: str,
    q: float = 0.0,
    steps: int = 160,
) -> dict[str, float]:
    """Central finite-difference Greeks for American options using CRR binomial pricing."""
    if T <= 0 or sigma <= 1e-12:
        return calculate_greeks(S, K, T, r, sigma, q)[option_type]

    ds = max(1e-4, S * 0.005)
    dsig = 0.005
    dr = 0.0025
    dt = min(1.0 / 365.0, T * 0.25)

    p0 = binomial_american_price(S, K, T, r, sigma, option_type, q, steps)
    p_up = binomial_american_price(S + ds, K, T, r, sigma, option_type, q, steps)
    p_dn = binomial_american_price(max(1e-4, S - ds), K, T, r, sigma, option_type, q, steps)
    delta = (p_up - p_dn) / (2.0 * ds)
    gamma = (p_up - 2.0 * p0 + p_dn) / (ds * ds)

    p_su = binomial_american_price(S, K, T, r, sigma + dsig, option_type, q, steps)
    p_sd = binomial_american_price(S, K, T, r, max(1e-4, sigma - dsig), option_type, q, steps)
    vega = ((p_su - p_sd) / (2.0 * dsig)) / 100.0

    p_ru = binomial_american_price(S, K, T, r + dr, sigma, option_type, q, steps)
    p_rd = binomial_american_price(S, K, T, r - dr, sigma, option_type, q, steps)
    rho = ((p_ru - p_rd) / (2.0 * dr)) / 100.0

    p_t = binomial_american_price(S, K, max(0.0, T - dt), r, sigma, option_type, q, steps)
    theta = (p_t - p0) / (dt * 365.0)

    # Approximate second-order Greeks from BSM for smooth display
    bsm_g = calculate_greeks(S, K, T, r, sigma, q)[option_type]
    return {
        "delta": float(delta),
        "gamma": float(gamma),
        "theta": float(theta),
        "vega": float(vega),
        "rho": float(rho),
        "vanna": bsm_g["vanna"],
        "vomma": bsm_g["vomma"],
        "charm": bsm_g["charm"],
    }


def solve_implied_volatility(
    market_price: float,
    S: float,
    K: float,
    T: float,
    r: float,
    option_type: str = "call",
    q: float = 0.0,
    style: str = "european",
) -> float:
    """Solve for annualized implied volatility using Brent's method with arbitrage bounds check."""
    _validate_inputs(S, K, T, 0.2)
    if T <= 0:
        raise ValueError("Cannot solve implied volatility for an expired option (T <= 0).")
    if not (math.isfinite(market_price) and market_price > 0):
        raise ValueError("Market option price must be positive.")

    opt = option_type.lower().strip()
    if opt not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'.")

    disc_q = math.exp(-q * T)
    disc_r = math.exp(-r * T)
    if opt == "call":
        lower = max(0.0, S * disc_q - K * disc_r) if style == "european" else max(0.0, S - K)
        upper = S * disc_q
    else:
        lower = max(0.0, K * disc_r - S * disc_q) if style == "european" else max(0.0, K - S)
        upper = K * disc_r if style == "european" else K

    if market_price < lower - 1e-6 or market_price > upper + 1e-6:
        raise ValueError(
            f"Market price {market_price:.4f} violates no-arbitrage bounds "
            f"[{lower:.4f}, {upper:.4f}]."
        )

    def objective(sigma: float) -> float:
        if style == "american":
            return binomial_american_price(S, K, T, r, sigma, opt, q, steps=120) - market_price
        c, p = black_scholes_pricing(S, K, T, r, sigma, q)
        return (c if opt == "call" else p) - market_price

    low_sig, high_sig = 1e-5, 5.0
    f_low = objective(low_sig)
    f_high = objective(high_sig)
    if abs(f_low) < 1e-7:
        return low_sig
    if f_high < 0:
        high_sig = 10.0
        f_high = objective(high_sig)
    if f_low * f_high > 0:
        raise ValueError("Implied volatility could not be bracketed for the given option price.")

    iv = brentq(objective, low_sig, high_sig, xtol=1e-7, maxiter=100)
    return float(iv)


def probability_of_profit(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    call_price: float,
    put_price: float,
    q: float = 0.0,
) -> dict[str, float]:
    """Risk-neutral probability of positive net P&L at expiry for long Call and long Put."""
    if T <= 0 or sigma <= 1e-12:
        fwd = S * math.exp((r - q) * max(0.0, T))
        return {
            "call_breakeven": float(K + call_price),
            "put_breakeven": float(max(0.0, K - put_price)),
            "call_pop_pct": 100.0 if fwd > (K + call_price) else 0.0,
            "put_pop_pct": 100.0 if fwd < (K - put_price) else 0.0,
        }

    sqrt_t = math.sqrt(T)
    drift = (r - q - 0.5 * sigma * sigma) * T
    call_be = K + call_price
    put_be = K - put_price

    d2_call = (math.log(S / call_be) + drift) / (sigma * sqrt_t) if call_be > 0 else 10.0
    call_pop = float(norm.cdf(d2_call) * 100.0)

    if put_be > 0:
        d2_put = (math.log(S / put_be) + drift) / (sigma * sqrt_t)
        put_pop = float(norm.cdf(-d2_put) * 100.0)
    else:
        put_pop = 0.0

    return {
        "call_breakeven": float(call_be),
        "put_breakeven": float(max(0.0, put_be)),
        "call_pop_pct": call_pop,
        "put_pop_pct": put_pop,
    }


def build_payoff_curves(
    S: float,
    K: float,
    T: float,
    r: float,
    sigma: float,
    q: float = 0.0,
    call_premium: float | None = None,
    put_premium: float | None = None,
    style: str = "european",
    points: int = 61,
) -> dict[str, list[float]]:
    """Build BOTH Net P&L (subtracting premium) and gross Option Value curves across spot range."""
    if call_premium is None or put_premium is None:
        eu_c, eu_p = black_scholes_pricing(S, K, T, r, sigma, q)
        call_premium = eu_c if call_premium is None else call_premium
        put_premium = eu_p if put_premium is None else put_premium

    low_s = max(0.01, min(S, K) * 0.7)
    high_s = max(S, K) * 1.3
    s_range = np.linspace(low_s, high_s, points)

    call_cur: list[float] = []
    put_cur: list[float] = []
    call_exp: list[float] = []
    put_exp: list[float] = []
    call_pnl_cur: list[float] = []
    put_pnl_cur: list[float] = []
    call_pnl_exp: list[float] = []
    put_pnl_exp: list[float] = []

    for sv in s_range:
        s_val = float(sv)
        if style == "american":
            c = binomial_american_price(s_val, K, T, r, sigma, "call", q, steps=80)
            p = binomial_american_price(s_val, K, T, r, sigma, "put", q, steps=80)
        else:
            c, p = black_scholes_pricing(s_val, K, T, r, sigma, q)
        ce = max(0.0, s_val - K)
        pe = max(0.0, K - s_val)
        call_cur.append(float(c))
        put_cur.append(float(p))
        call_exp.append(float(ce))
        put_exp.append(float(pe))
        call_pnl_cur.append(float(c - call_premium))
        put_pnl_cur.append(float(p - put_premium))
        call_pnl_exp.append(float(ce - call_premium))
        put_pnl_exp.append(float(pe - put_premium))

    return {
        "s_range": [float(v) for v in s_range],
        "call_current": call_cur,
        "call_expiry": call_exp,
        "put_current": put_cur,
        "put_expiry": put_exp,
        "call_pnl_current": call_pnl_cur,
        "call_pnl_expiry": call_pnl_exp,
        "put_pnl_current": put_pnl_cur,
        "put_pnl_expiry": put_pnl_exp,
    }


def _find_breakevens(s_grid: np.ndarray, pnl_grid: np.ndarray) -> list[float]:
    bes: list[float] = []
    for i in range(len(s_grid) - 1):
        y1, y2 = float(pnl_grid[i]), float(pnl_grid[i + 1])
        if y1 == 0.0:
            bes.append(float(s_grid[i]))
        elif (y1 < 0 < y2) or (y1 > 0 > y2):
            frac = -y1 / (y2 - y1)
            bes.append(float(s_grid[i] + frac * (s_grid[i + 1] - s_grid[i])))
    return [round(b, 4) for b in bes]


def preset_strategy_legs(preset: str, S: float, step: float | None = None) -> list[dict[str, Any]]:
    """Build common multi-leg option strategy definitions around spot S."""
    if step is None:
        if S >= 1000:
            step = max(50.0, round(S * 0.05 / 10.0) * 10.0)
        elif S >= 100:
            step = max(5.0, round(S * 0.05))
        else:
            step = max(1.0, round(S * 0.05, 1))
    atm = round(S / step) * step if step >= 1 else round(S, 1)

    p = preset.lower().strip()
    if p == "bull_call_spread":
        return [
            {"option_type": "call", "side": "long", "strike": atm, "qty": 1},
            {"option_type": "call", "side": "short", "strike": atm + step, "qty": 1},
        ]
    if p == "bear_put_spread":
        return [
            {"option_type": "put", "side": "long", "strike": atm, "qty": 1},
            {"option_type": "put", "side": "short", "strike": max(step, atm - step), "qty": 1},
        ]
    if p == "long_straddle":
        return [
            {"option_type": "call", "side": "long", "strike": atm, "qty": 1},
            {"option_type": "put", "side": "long", "strike": atm, "qty": 1},
        ]
    if p == "long_strangle":
        return [
            {"option_type": "call", "side": "long", "strike": atm + step, "qty": 1},
            {"option_type": "put", "side": "long", "strike": max(step, atm - step), "qty": 1},
        ]
    if p == "iron_condor":
        return [
            {
                "option_type": "put",
                "side": "long",
                "strike": max(0.5 * step, atm - 2 * step),
                "qty": 1,
            },
            {"option_type": "put", "side": "short", "strike": max(step, atm - step), "qty": 1},
            {"option_type": "call", "side": "short", "strike": atm + step, "qty": 1},
            {"option_type": "call", "side": "long", "strike": atm + 2 * step, "qty": 1},
        ]
    if p == "covered_call":
        return [
            {"option_type": "stock", "side": "long", "strike": S, "qty": 1},
            {"option_type": "call", "side": "short", "strike": atm + step, "qty": 1},
        ]
    if p == "long_put":
        return [{"option_type": "put", "side": "long", "strike": atm, "qty": 1}]
    return [{"option_type": "call", "side": "long", "strike": atm, "qty": 1}]


def evaluate_strategy(
    S: float,
    T: float,
    r: float,
    sigma: float,
    legs: list[dict[str, Any]],
    q: float = 0.0,
) -> dict[str, Any]:
    """Price a multi-leg strategy with net P&L, net Greeks, breakevens, and max profit/loss."""
    if not legs:
        raise ValueError("Strategy must include at least one leg.")

    priced_legs: list[dict[str, Any]] = []
    strikes = [float(leg["strike"]) for leg in legs if leg.get("option_type") != "stock"]
    min_k = min([S] + strikes)
    max_k = max([S] + strikes)
    s_grid = np.linspace(max(0.01, min_k * 0.65), max_k * 1.35, 121)

    total_cost = 0.0
    net_upside_slope = 0.0
    net_greeks = {k: 0.0 for k in ("delta", "gamma", "theta", "vega", "rho")}
    pnl_current = np.zeros_like(s_grid)
    pnl_expiry = np.zeros_like(s_grid)

    for leg in legs:
        opt_type = str(leg["option_type"]).lower().strip()
        side = str(leg["side"]).lower().strip()
        sign = 1.0 if side == "long" else -1.0
        qty = float(leg.get("qty", 1))
        strike = float(leg.get("strike", S))

        if opt_type == "stock":
            entry = float(leg.get("premium_override") or S)
            total_cost += sign * qty * entry
            net_upside_slope += sign * qty
            net_greeks["delta"] += sign * qty
            pnl_current += sign * qty * (s_grid - entry)
            pnl_expiry += sign * qty * (s_grid - entry)
            priced_legs.append({
                "option_type": "stock",
                "side": side,
                "strike": entry,
                "qty": qty,
                "unit_price": entry,
            })
            continue

        c_p, p_p = black_scholes_pricing(S, strike, T, r, sigma, q)
        theo_price = c_p if opt_type == "call" else p_p
        entry = (
            float(leg["premium_override"])
            if leg.get("premium_override") is not None
            else theo_price
        )
        g = calculate_greeks(S, strike, T, r, sigma, q)[opt_type]

        total_cost += sign * qty * entry
        for k in net_greeks:
            net_greeks[k] += sign * qty * g[k]

        leg_cur = np.array([
            black_scholes_pricing(float(sv), strike, T, r, sigma, q)[0 if opt_type == "call" else 1]
            for sv in s_grid
        ])
        leg_exp = (
            np.maximum(0.0, s_grid - strike)
            if opt_type == "call"
            else np.maximum(0.0, strike - s_grid)
        )
        pnl_current += sign * qty * (leg_cur - entry)
        pnl_expiry += sign * qty * (leg_exp - entry)
        if opt_type == "call":
            net_upside_slope += sign * qty

        priced_legs.append({
            "option_type": opt_type,
            "side": side,
            "strike": strike,
            "qty": qty,
            "unit_price": float(entry),
        })

    # Detect unbounded upside/downside slope
    unlimited_profit = net_upside_slope > 1e-9
    unlimited_loss = net_upside_slope < -1e-9

    max_profit = None if unlimited_profit else float(np.max(pnl_expiry))
    max_loss = None if unlimited_loss else float(np.min(pnl_expiry))
    breakevens = _find_breakevens(s_grid, pnl_expiry)

    return {
        "legs": priced_legs,
        "net_debit": float(total_cost),  # positive = debit paid, negative = credit received
        "net_greeks": net_greeks,
        "max_profit": max_profit,
        "max_loss": max_loss,
        "unlimited_profit": unlimited_profit,
        "unlimited_loss": unlimited_loss,
        "breakevens": breakevens,
        "s_range": [float(v) for v in s_grid],
        "pnl_current": [float(v) for v in pnl_current],
        "pnl_expiry": [float(v) for v in pnl_expiry],
    }
