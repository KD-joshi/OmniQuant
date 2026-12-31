"""OmniQuant FastAPI application — decoupled deterministic quant API + optional AI narration."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.config import get_settings
from backend.data_provider import get_market_data_provider
from backend.llm_advisor import (
    EDUCATIONAL_DISCLAIMER,
    generate_trade_ideas,
    get_advice_with_metadata,
    get_algorithmic_ideas,
    stream_advice_events,
)
from backend.middleware import (
    RequestContextAndSecurityMiddleware,
    configure_logging,
    enforce_rate_limit,
    sanitize_for_json,
)
from backend.monte_carlo import run_portfolio_analysis
from backend.options_pricing import (
    binomial_american_greeks,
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
from backend.scanner import scan_market
from backend.schemas import (
    AdviceRequest,
    ImpliedVolRequest,
    NarrateIdeasRequest,
    OptionsRequest,
    OptionsStrategyRequest,
    SimulationRequest,
    SymbolResolveRequest,
    TradeIdeasRequest,
)
from backend.symbol_master import get_symbol_master

settings = get_settings()
configure_logging(settings.log_level)
logger = logging.getLogger("omniquant.api")

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)

app.add_middleware(RequestContextAndSecurityMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=bool(settings.allowed_origins),
    allow_methods=["GET", "POST", "HEAD", "OPTIONS"],
    allow_headers=["Content-Type", "X-Request-ID"],
)


def _error_response(request: Request, status_code: int, code: str, message: str) -> HTTPException:
    req_id = getattr(request.state, "request_id", "unknown")
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "request_id": req_id},
    )


def _safe_json(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(content=sanitize_for_json(payload))


def _load_spot_and_vol(
    ticker: str,
    prefer_nse: bool = False,
) -> tuple[float, float, str, str, list[str], str]:
    prov = get_market_data_provider()
    hist = prov.fetch_history(ticker, lookback_days=252, prefer_nse=prefer_nse)
    close = hist.df["Close"].astype(float)
    spot = float(close.iloc[-1])
    log_rets = np.log(close / close.shift(1)).replace([np.inf, -np.inf], np.nan).dropna()
    sigma = float(log_rets.std(ddof=1) * np.sqrt(252.0)) if len(log_rets) > 1 else 0.25
    if not np.isfinite(sigma) or sigma <= 0:
        sigma = 0.25
    last_ts = hist.df.index[-1].strftime("%Y-%m-%d")
    return spot, sigma, hist.resolved_ticker, hist.currency, hist.warnings, last_ts


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    req_id = getattr(request.state, "request_id", "unknown")
    logger.exception("unhandled_error", extra={"request_id": req_id, "path": request.url.path})
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "code": "internal_error",
                "message": "An unexpected server error occurred. Please retry.",
                "request_id": req_id,
            }
        },
    )


@app.get("/api/ping")
@app.head("/api/ping")
async def ping() -> Response:
    """Lightweight uptime endpoint."""
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": settings.app_version,
        "timestamp": datetime.now(UTC).isoformat(),
    }


@app.get("/api/ready")
async def ready() -> dict[str, Any]:
    return {
        "status": "ready",
        "version": settings.app_version,
        "cache_backend": "upstash_redis" if settings.has_upstash else "in_memory",
        "llm_configured": {
            "gemini": bool(settings.gemini_api_key),
            "groq": bool(settings.groq_api_key),
        },
        "models": {
            "gemini": settings.gemini_model,
            "gemini_fallback": settings.gemini_fallback_model,
            "groq": settings.groq_model,
        },
        "timestamp": datetime.now(UTC).isoformat(),
    }


@app.post("/api/symbols/resolve")
def resolve_symbols(req: SymbolResolveRequest, request: Request) -> JSONResponse:
    enforce_rate_limit(request, "symbols", settings.rate_limit_per_minute)
    master = get_symbol_master()
    resolved = [
        master.resolve(raw=item.raw, isin=item.isin, prefer_indian=req.prefer_indian)
        for item in req.items
    ]
    return _safe_json({"results": resolved})


@app.post("/api/simulate")
def simulate(req: SimulationRequest, request: Request) -> JSONResponse:
    """Fast deterministic Monte Carlo simulation (decoupled from slow LLM calls)."""
    enforce_rate_limit(request, "simulate", settings.rate_limit_per_minute)
    try:
        result = run_portfolio_analysis(
            tickers=req.tickers,
            initial_investment=req.initial_investment,
            num_simulations=req.num_simulations,
            num_days=req.num_days,
            ticker_amounts=req.ticker_amounts,
            currency=req.currency,
            var_percentile=req.var_percentile,
            model=req.model,
            drift_model=req.drift_model,
            rebalance_mode=req.rebalance_mode,
            risk_free_rate=req.risk_free_rate,
            seed=req.seed,
            antithetic=req.antithetic,
            student_t_df=req.student_t_df,
            lookback_days=req.lookback_days,
            prefer_nse=req.prefer_nse,
        )
        return _safe_json(result)
    except ValueError as exc:
        raise _error_response(request, 400, "invalid_simulation_input", str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "simulate_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "market_data_error",
            "Unable to complete portfolio simulation right now.",
        ) from exc


@app.post("/api/advise")
def advise(req: AdviceRequest, request: Request) -> JSONResponse:
    """Separate AI narration endpoint for Monte Carlo simulation outputs."""
    enforce_rate_limit(request, "ai", settings.rate_limit_ai_per_minute)
    result = get_advice_with_metadata(
        tickers=req.tickers,
        initial_investment=req.initial_investment,
        expected_value=req.expected_value,
        floor_value=req.floor_value,
        var_loss=req.var_loss,
        var_percentile=req.var_percentile,
        num_days=req.num_days,
        currency=req.currency,
        cvar_loss=req.cvar_loss,
        prob_loss_pct=req.prob_loss_pct,
        model=req.model,
        annualized_volatility_pct=req.annualized_volatility_pct,
    )
    return _safe_json(result)


@app.post("/api/advise/stream")
def advise_stream(req: AdviceRequest, request: Request) -> StreamingResponse:
    """SSE streaming endpoint for progressive AI narration."""
    enforce_rate_limit(request, "ai", settings.rate_limit_ai_per_minute)
    payload = {
        "tickers": req.tickers,
        "initial_investment": req.initial_investment,
        "expected_value": req.expected_value,
        "floor_value": req.floor_value,
        "var_loss": req.var_loss,
        "var_percentile": req.var_percentile,
        "num_days": req.num_days,
        "currency": req.currency,
        "cvar_loss": req.cvar_loss,
        "prob_loss_pct": req.prob_loss_pct,
        "model": req.model,
        "annualized_volatility_pct": req.annualized_volatility_pct,
    }
    return StreamingResponse(stream_advice_events(payload), media_type="text/event-stream")


@app.post("/api/options")
def calculate_options(req: OptionsRequest, request: Request) -> JSONResponse:
    """BSM & CRR American options pricing with 1st/2nd-order Greeks & Net P&L."""
    enforce_rate_limit(request, "options", settings.rate_limit_per_minute)
    try:
        spot, hist_sigma, resolved_ticker, currency, warnings, data_ts = _load_spot_and_vol(
            req.ticker, prefer_nse=req.prefer_nse
        )
        sigma = (
            float(req.volatility_override)
            if req.volatility_override is not None
            else hist_sigma
        )
        r = (
            float(req.risk_free_rate)
            if req.risk_free_rate is not None
            else settings.default_risk_free_rate(currency)
        )
        q = float(req.dividend_yield)
        T = req.days_to_expiry / 365.0
        K = float(req.strike_price)

        inferred_style = infer_option_style(resolved_ticker)
        style = inferred_style if req.option_style == "auto" else req.option_style

        eu_call, eu_put = black_scholes_pricing(spot, K, T, r, sigma, q)
        if style == "american":
            call_price = binomial_american_price(spot, K, T, r, sigma, "call", q)
            put_price = binomial_american_price(spot, K, T, r, sigma, "put", q)
            greeks = {
                "call": binomial_american_greeks(spot, K, T, r, sigma, "call", q),
                "put": binomial_american_greeks(spot, K, T, r, sigma, "put", q),
            }
        else:
            call_price, put_price = eu_call, eu_put
            greeks = calculate_greeks(spot, K, T, r, sigma, q)
            if inferred_style == "american":
                warnings.append(
                    f"'{resolved_ticker}' typically lists American-style options; "
                    "European BSM omits early-exercise value."
                )

        pop = probability_of_profit(spot, K, T, r, sigma, call_price, put_price, q)
        payoff_data = build_payoff_curves(
            spot, K, T, r, sigma, q=q, call_premium=call_price, put_premium=put_price, style=style
        )
        return _safe_json({
            "requested_ticker": req.ticker,
            "resolved_ticker": resolved_ticker,
            "currency": currency,
            "option_style": style,
            "inferred_market_style": inferred_style,
            "current_price": spot,
            "calculated_volatility": sigma,
            "historical_volatility": hist_sigma,
            "volatility_source": (
                "override" if req.volatility_override is not None else "historical_log_return"
            ),
            "risk_free_rate_used": r,
            "dividend_yield_used": q,
            "call_price": call_price,
            "put_price": put_price,
            "european_call_price": eu_call,
            "european_put_price": eu_put,
            "early_exercise_premium": {
                "call": float(max(0.0, call_price - eu_call)),
                "put": float(max(0.0, put_price - eu_put)),
            },
            "greeks": greeks,
            "breakevens_and_pop": pop,
            "payoff_data": payoff_data,
            "data_timestamp": data_ts,
            "warnings": warnings,
        })
    except ValueError as exc:
        raise _error_response(request, 400, "invalid_options_input", str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "options_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "options_error",
            "Unable to price option contract right now.",
        ) from exc


@app.post("/api/options/iv")
def calculate_implied_volatility(req: ImpliedVolRequest, request: Request) -> JSONResponse:
    """Solve implied volatility from an observed option market price using Brent's method."""
    enforce_rate_limit(request, "options", settings.rate_limit_per_minute)
    try:
        spot, _, resolved_ticker, currency, warnings, data_ts = _load_spot_and_vol(
            req.ticker, prefer_nse=req.prefer_nse
        )
        r = (
            float(req.risk_free_rate)
            if req.risk_free_rate is not None
            else settings.default_risk_free_rate(currency)
        )
        style = (
            infer_option_style(resolved_ticker)
            if req.option_style == "auto"
            else req.option_style
        )
        T = req.days_to_expiry / 365.0
        iv = solve_implied_volatility(
            market_price=req.market_price,
            S=spot,
            K=req.strike_price,
            T=T,
            r=r,
            option_type=req.option_type,
            q=req.dividend_yield,
            style=style,
        )
        return _safe_json({
            "resolved_ticker": resolved_ticker,
            "currency": currency,
            "current_price": spot,
            "option_style": style,
            "implied_volatility": iv,
            "implied_volatility_pct": iv * 100.0,
            "risk_free_rate_used": r,
            "data_timestamp": data_ts,
            "warnings": warnings,
        })
    except ValueError as exc:
        raise _error_response(request, 400, "invalid_iv_input", str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "iv_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "iv_error",
            "Unable to solve implied volatility right now.",
        ) from exc


@app.post("/api/options/strategy")
def calculate_options_strategy(req: OptionsStrategyRequest, request: Request) -> JSONResponse:
    """Evaluate a multi-leg options strategy (preset or custom legs)."""
    enforce_rate_limit(request, "options", settings.rate_limit_per_minute)
    try:
        spot, hist_sigma, resolved_ticker, currency, warnings, data_ts = _load_spot_and_vol(
            req.ticker, prefer_nse=req.prefer_nse
        )
        sigma = (
            float(req.volatility_override)
            if req.volatility_override is not None
            else hist_sigma
        )
        r = (
            float(req.risk_free_rate)
            if req.risk_free_rate is not None
            else settings.default_risk_free_rate(currency)
        )
        T = req.days_to_expiry / 365.0

        if req.preset == "custom":
            if not req.legs:
                raise ValueError("Provide at least one leg when preset is 'custom'.")
            legs = [leg.model_dump() for leg in req.legs]
        else:
            legs = preset_strategy_legs(req.preset, spot)

        result = evaluate_strategy(S=spot, T=T, r=r, sigma=sigma, legs=legs, q=req.dividend_yield)
        result.update({
            "resolved_ticker": resolved_ticker,
            "currency": currency,
            "current_price": spot,
            "volatility_used": sigma,
            "risk_free_rate_used": r,
            "preset": req.preset,
            "data_timestamp": data_ts,
            "warnings": warnings,
        })
        return _safe_json(result)
    except ValueError as exc:
        raise _error_response(request, 400, "invalid_strategy_input", str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "strategy_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "strategy_error",
            "Unable to evaluate options strategy right now.",
        ) from exc


@app.get("/api/options/chain/{ticker}")
def get_option_chain(ticker: str, request: Request, expiry: str | None = None) -> JSONResponse:
    """Best-effort live option chain endpoint for populating strike/IV selectors."""
    enforce_rate_limit(request, "options", settings.rate_limit_per_minute)
    cleaned = ticker.strip().upper()
    import re
    if not re.match(r"^[A-Z0-9.^&=-]{1,18}$", cleaned):
        raise _error_response(request, 400, "invalid_ticker", "Invalid ticker format.")
    try:
        chain = get_market_data_provider().fetch_option_chain(cleaned, expiry=expiry)
        return _safe_json(chain)
    except ValueError as exc:
        raise _error_response(request, 404, "option_chain_unavailable", str(exc)) from exc
    except Exception as exc:
        logger.warning(
            "option_chain_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "option_chain_error",
            "Option chain unavailable right now.",
        ) from exc


@app.post("/api/trade_ideas")
def get_trade_ideas(req: TradeIdeasRequest, request: Request) -> JSONResponse:
    """Fast deterministic technical screener with multi-factor regime scorecard."""
    enforce_rate_limit(request, "scanner", settings.rate_limit_per_minute)
    try:
        market_data = scan_market(req.tickers, prefer_nse=req.prefer_nse)
        if not market_data:
            raise ValueError("Could not fetch valid market data for any provided tickers.")

        if req.include_ai:
            analysis = generate_trade_ideas(market_data)
        else:
            analysis = get_algorithmic_ideas(market_data)

        return _safe_json({
            "market_data": market_data,
            "ai_analysis": analysis,
            "disclaimer": EDUCATIONAL_DISCLAIMER,
        })
    except ValueError as exc:
        raise _error_response(request, 400, "invalid_scan_input", str(exc)) from exc
    except Exception as exc:
        logger.exception(
            "scan_failed",
            extra={"request_id": getattr(request.state, "request_id", "unknown")},
        )
        raise _error_response(
            request,
            502,
            "scan_error",
            "Unable to scan tickers right now.",
        ) from exc


@app.post("/api/trade_ideas/narrate")
def narrate_trade_ideas(req: NarrateIdeasRequest, request: Request) -> JSONResponse:
    """Decoupled LLM commentary endpoint over pre-computed technical scan metrics."""
    enforce_rate_limit(request, "ai", settings.rate_limit_ai_per_minute)
    subset = {t: req.market_data[t] for t in req.tickers if t in req.market_data}
    if not subset:
        raise _error_response(
            request,
            400,
            "missing_market_data",
            "No matching market data provided for narration.",
        )
    analysis = generate_trade_ideas(subset)
    return _safe_json({"ai_analysis": analysis, "disclaimer": EDUCATIONAL_DISCLAIMER})


# Serve frontend statically across local dev, Docker, and Vercel.
# (Vercel also supports FastAPI StaticFiles promotion and forwards non-API paths here.)
_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if settings.enable_local_static and _FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="frontend")
