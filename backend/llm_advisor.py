"""LLM advisor using google-genai SDK + active Groq models with Pydantic validation."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

from pydantic import ValidationError

from backend.config import get_settings
from backend.schemas import TradeInsightItem

logger = logging.getLogger("omniquant.llm")

EDUCATIONAL_DISCLAIMER = (
    "Educational quantitative analysis based on historical data and theoretical models — "
    "not personalized investment, tax, or trading advice (SEBI/SEC non-advisory notice). "
    "Past performance does not guarantee future results."
)

# Allow-listed metric keys forwarded to LLMs (blocks prompt injection via extra fields)
_SAFE_METRIC_KEYS = (
    "current_price",
    "currency",
    "volatility",
    "sma_20",
    "sma_50",
    "rsi_14",
    "macd",
    "macd_signal",
    "macd_hist",
    "1_month_return",
    "atr_pct",
    "bb_pct_b",
    "bb_bandwidth_pct",
    "adx_14",
    "volume_zscore",
    "dist_52w_high_pct",
    "dist_52w_low_pct",
    "beta",
    "hv_percentile",
    "days_to_earnings",
)


def format_horizon(num_days: int) -> str:
    if num_days >= 245 and num_days % 252 == 0:
        yrs = num_days // 252
        return f"{yrs} Year" if yrs == 1 else f"{yrs} Years"
    if num_days >= 20 and num_days % 21 == 0:
        mos = num_days // 21
        return f"{mos} Month" if mos == 1 else f"{mos} Months"
    return f"{num_days} Trading Day" if num_days == 1 else f"{num_days} Trading Days"


def _currency_symbol(currency: str) -> str:
    return "₹" if currency.upper() == "INR" else "$"


def _sanitize_market_data_for_prompt(
    market_data: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    sanitized: dict[str, dict[str, Any]] = {}
    for ticker, data in market_data.items():
        clean_t = str(ticker).strip().upper()[:18]
        entry: dict[str, Any] = {}
        for k in _SAFE_METRIC_KEYS:
            v = data.get(k)
            if isinstance(v, (int, float)):
                entry[k] = round(float(v), 4)
            elif isinstance(v, str) and len(v) <= 12:
                entry[k] = v
        scorecard = data.get("scorecard")
        if isinstance(scorecard, dict):
            entry["quantitative_regime"] = str(scorecard.get("regime_label", ""))[:40]
            entry["composite_score"] = scorecard.get("composite_score")
        sanitized[clean_t] = entry
    return sanitized


def _call_gemini_text(
    prompt: str,
    json_mode: bool = False,
    model_name: str | None = None,
) -> str:
    """Invoke Gemini via the official google-genai SDK (replaces deprecated google-generativeai)."""
    settings = get_settings()
    api_key = settings.gemini_api_key
    if not api_key:
        raise ValueError("GEMINI_API_KEY / GOOGLE_API_KEY is not configured.")

    from google import genai
    from google.genai import types

    target_model = (model_name or settings.gemini_model).strip()
    timeout_ms = int(settings.llm_timeout_seconds * 1000)
    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(timeout=timeout_ms),
    )

    cfg_kwargs: dict[str, Any] = {}
    if json_mode:
        cfg_kwargs["response_mime_type"] = "application/json"
    else:
        cfg_kwargs["temperature"] = 0.3

    lower_model = target_model.lower()
    if "helium" in lower_model:
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="minimal")
    elif "hydrogen" in lower_model:
        cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level="low")

    response = client.models.generate_content(
        model=target_model,
        contents=prompt,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )
    text = getattr(response, "text", None)
    if not text:
        raise ValueError("Gemini returned an empty response.")
    return text.strip()


def _gemini_model_chain() -> list[str]:
    settings = get_settings()
    chain = [settings.gemini_model]
    if settings.gemini_fallback_model and settings.gemini_fallback_model != settings.gemini_model:
        chain.append(settings.gemini_fallback_model)
    return [m for m in chain if m]


def _call_groq_text(prompt: str, system_prompt: str, json_mode: bool = False) -> str:
    """Invoke Groq using an active configurable model (default: openai/gpt-oss-20b)."""
    settings = get_settings()
    api_key = settings.groq_api_key
    if not api_key:
        raise ValueError("GROQ_API_KEY is not configured.")

    from groq import Groq

    client = Groq(api_key=api_key, timeout=settings.llm_timeout_seconds)
    kwargs: dict[str, Any] = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "model": settings.groq_model,
        "temperature": 0.3,
    }
    if "gpt-oss" in settings.groq_model.lower():
        # Per Groq docs, gpt-oss models reject reasoning_format; use include_reasoning instead.
        kwargs["include_reasoning"] = False
        kwargs["reasoning_effort"] = "low"
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    completion = client.chat.completions.create(**kwargs)
    text = completion.choices[0].message.content if completion.choices else None
    if not text:
        raise ValueError("Groq returned an empty response.")
    return text.strip()


def get_algorithmic_advice(
    tickers: list[str],
    initial_investment: float,
    expected_value: float,
    floor_value: float,
    var_loss: float,
    var_percentile: float,
    num_days: int = 252,
    currency: str = "USD",
    cvar_loss: float | None = None,
    prob_loss_pct: float | None = None,
) -> str:
    """
    Deterministic, mathematically accurate portfolio risk summary.
    Explicitly separates VaR LOSS (V0 - Q_alpha(VT)) from Projected Floor Value (Q_alpha(VT)).
    """
    confidence = 100.0 - var_percentile
    sym = _currency_symbol(currency)
    horizon = format_horizon(num_days)
    expected_return_pct = (
        ((expected_value / initial_investment) - 1.0) * 100.0
        if initial_investment > 0
        else 0.0
    )
    var_loss_pct = (var_loss / initial_investment) * 100.0 if initial_investment > 0 else 0.0

    extra_tail = ""
    if cvar_loss is not None:
        cvar_pct = (cvar_loss / initial_investment) * 100.0 if initial_investment > 0 else 0.0
        extra_tail = (
            f" Beyond that threshold, Expected Shortfall (CVaR) averages a "
            f"{cvar_pct:.1f}% loss ({sym}{cvar_loss:,.2f})."
        )
    prob_sentence = (
        f" Approximately {prob_loss_pct:.1f}% of simulated paths finish below starting capital."
        if prob_loss_pct is not None
        else ""
    )

    if var_loss_pct <= 0:
        risk_band = "low historical downside relative to the modeled drift"
    elif expected_return_pct > 0 and var_loss_pct < 20.0:
        risk_band = "moderate downside risk relative to the projected return"
    elif expected_return_pct > 0 and var_loss_pct < 35.0:
        risk_band = "material downside exposure that warrants position-sizing discipline"
    else:
        risk_band = "elevated downside risk relative to expected reward"

    return (
        f"Over {horizon.lower()}, the simulation projects an average value of "
        f"{sym}{expected_value:,.2f} ({expected_return_pct:+.1f}% vs "
        f"{sym}{initial_investment:,.2f}) for {', '.join(tickers)}. "
        f"At {confidence:.0f}% confidence, Value at Risk (VaR) is a loss of "
        f"{sym}{max(0.0, var_loss):,.2f} ({var_loss_pct:.1f}%), corresponding to a projected "
        f"floor value of {sym}{floor_value:,.2f}.{extra_tail}{prob_sentence}\n\n"
        f"Overall this reflects {risk_band}. These simulations are statistical projections "
        f"from historical returns and model assumptions — not guarantees or investment advice."
    )


def get_advice_with_metadata(
    tickers: list[str],
    initial_investment: float,
    expected_value: float,
    floor_value: float,
    var_loss: float,
    var_percentile: float,
    num_days: int = 252,
    currency: str = "USD",
    cvar_loss: float | None = None,
    prob_loss_pct: float | None = None,
    model: str = "gbm",
    annualized_volatility_pct: float | None = None,
) -> dict[str, str]:
    """Generate concise portfolio risk narration with Gemini -> Groq -> Algorithmic waterfall."""
    settings = get_settings()
    confidence = 100.0 - var_percentile
    sym = _currency_symbol(currency)
    horizon = format_horizon(num_days)
    var_loss_pct = (var_loss / initial_investment) * 100.0 if initial_investment > 0 else 0.0
    cvar_line = (
        f"{confidence:.0f}% Expected Shortfall (CVaR Loss): {sym}{cvar_loss:,.2f}"
        if cvar_loss is not None
        else ""
    )
    vol_line = (
        f"Annualized Portfolio Volatility: {annualized_volatility_pct:.1f}%"
        if annualized_volatility_pct is not None
        else ""
    )
    prob_line = (
        f"Probability of Finishing Below Initial Capital: {prob_loss_pct:.1f}%"
        if prob_loss_pct is not None
        else ""
    )

    prompt = (
        "You are an objective quantitative risk analyst summarizing a Monte Carlo simulation. "
        "Do NOT give buy/sell recommendations. Use plain text only (no markdown headings or "
        "bolding), in 2 concise paragraphs totaling under 110 words.\n\n"
        f"Holdings: {', '.join(tickers)}\n"
        f"Horizon: {horizon}\n"
        f"Return Model: {model}\n"
        f"Initial Investment: {sym}{initial_investment:,.2f}\n"
        f"Expected (Mean) Terminal Value: {sym}{expected_value:,.2f}\n"
        f"{confidence:.0f}% VaR Loss (Max Expected Loss): {sym}{var_loss:,.2f} "
        f"({var_loss_pct:.1f}%)\n"
        f"{confidence:.0f}% Projected Floor Value: {sym}{floor_value:,.2f}\n"
        f"{cvar_line}\n{vol_line}\n{prob_line}\n\n"
        "Explain what the VaR loss versus floor value means relative to expected return, "
        "and remind the user that simulations are model-based estimates, not guarantees."
    )

    if settings.gemini_api_key:
        for model_name in _gemini_model_chain():
            try:
                text = _call_gemini_text(prompt, json_mode=False, model_name=model_name)
                return {"advice": text, "provider_used": "gemini", "model_used": model_name}
            except Exception as exc:
                logger.warning(
                    "Gemini advice (%s) failed (%s); trying next fallback",
                    model_name,
                    type(exc).__name__,
                )

    if settings.groq_api_key:
        try:
            text = _call_groq_text(
                prompt,
                system_prompt=(
                    "You are an objective quantitative risk educator. "
                    "Plain text only, under 110 words."
                ),
                json_mode=False,
            )
            return {"advice": text, "provider_used": "groq", "model_used": settings.groq_model}
        except Exception as exc:
            logger.warning(
                "Groq advice failed (%s); falling back to algorithmic summary",
                type(exc).__name__,
            )

    return {
        "advice": get_algorithmic_advice(
            tickers=tickers,
            initial_investment=initial_investment,
            expected_value=expected_value,
            floor_value=floor_value,
            var_loss=var_loss,
            var_percentile=var_percentile,
            num_days=num_days,
            currency=currency,
            cvar_loss=cvar_loss,
            prob_loss_pct=prob_loss_pct,
        ),
        "provider_used": "algorithmic",
        "model_used": "deterministic_risk_summary",
    }


def get_advice(
    tickers: list[str],
    initial_investment: float,
    expected_value: float,
    var_custom: float,
    var_percentile: float,
    currency: str = "USD",
    num_days: int = 252,
    floor_value: float | None = None,
) -> str:
    """Backward-compatible wrapper where `var_custom` is interpreted as VaR LOSS."""
    fv = floor_value if floor_value is not None else (initial_investment - var_custom)
    return get_advice_with_metadata(
        tickers=tickers,
        initial_investment=initial_investment,
        expected_value=expected_value,
        floor_value=fv,
        var_loss=var_custom,
        var_percentile=var_percentile,
        num_days=num_days,
        currency=currency,
    )["advice"]


def stream_advice_events(payload: dict[str, Any]) -> Iterator[str]:
    """Yield Server-Sent Events (SSE) chunks for progressive UI narration."""
    result = get_advice_with_metadata(**payload)
    meta_event = json.dumps({
        "type": "meta",
        "provider_used": result["provider_used"],
        "model_used": result["model_used"],
    })
    yield f"data: {meta_event}\n\n"
    words = result["advice"].split(" ")
    for i in range(0, len(words), 6):
        chunk = " ".join(words[i:i + 6]) + (" " if i + 6 < len(words) else "")
        yield f"data: {json.dumps({'type': 'chunk', 'text': chunk})}\n\n"
    yield f"data: {json.dumps({'type': 'done'})}\n\n"


def get_algorithmic_ideas(market_data: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Transparent multi-factor educational regime summaries (non-advisory)."""
    result: dict[str, Any] = {}
    for ticker, data in market_data.items():
        scorecard = data.get("scorecard") or {}
        score = float(scorecard.get("composite_score", 0.0))
        regime = str(scorecard.get("regime_label", "Neutral / Range-Bound"))
        rsi = float(data.get("rsi_14", 50.0))
        macd = float(data.get("macd", 0.0))
        signal = float(data.get("macd_signal", 0.0))
        price = float(data.get("current_price", 0.0))
        sma_50 = float(data.get("sma_50", price))
        hv_pct = float(data.get("hv_percentile", 50.0))
        adx = float(data.get("adx_14", 20.0))
        earnings_warn = data.get("earnings_warning")

        trend_txt = "above" if price >= sma_50 else "below"
        macd_txt = "above" if macd >= signal else "below"
        tech_summary = (
            f"Multi-factor score {score:+.1f}/100 ({regime}). Wilder RSI(14) is {rsi:.1f}, "
            f"price sits {trend_txt} SMA(50), MACD is {macd_txt} its signal line, "
            f"ADX(14) is {adx:.1f}, and 20d realized volatility ranks at the "
            f"{hv_pct:.0f}th percentile."
        )

        if earnings_warn:
            opt_mech = "Defined-Risk Spread / Wait Post-Earnings"
            opt_rat = (
                f"{earnings_warn} Historically, short-dated options experience elevated "
                "implied-volatility crush after announcements."
            )
        elif hv_pct >= 75:
            opt_mech = "Defined-Risk Credit / Volatility Spread Study"
            opt_rat = (
                "Realized volatility sits near the top of its 1-year range, making option "
                "premiums relatively expensive compared with calm regimes."
            )
        elif score >= 35 and adx >= 20:
            opt_mech = "Bull Call Debit Spread (Educational Study)"
            opt_rat = (
                "Upward trend and momentum align; debit spreads cap theta decay and defined "
                "downside compared with naked long options."
            )
        elif score <= -35 and adx >= 20:
            opt_mech = "Bear Put Debit Spread (Educational Study)"
            opt_rat = (
                "Downward trend and negative momentum align; debit spreads express downside "
                "sensitivity while capping cost."
            )
        else:
            opt_mech = "Range-Bound / Iron Condor Mechanics Study"
            opt_rat = (
                "Mixed or low-ADX directional signals favor studying defined-risk neutral "
                "structures or waiting for trend confirmation."
            )

        item = TradeInsightItem(
            regime_label=regime,
            technical_summary=tech_summary,
            options_mechanic=opt_mech,
            options_rationale=opt_rat,
        )
        result[ticker] = item.model_dump()

    result["provider_used"] = "algorithmic"
    result["model_used"] = "multi_factor_technical_scorecard"
    result["disclaimer"] = EDUCATIONAL_DISCLAIMER
    return result


def _validate_llm_ideas(raw_json: str, expected_tickers: list[str]) -> dict[str, Any]:
    parsed = json.loads(raw_json)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response must be a JSON object.")

    validated: dict[str, Any] = {}
    for ticker in expected_tickers:
        entry = parsed.get(ticker)
        if not isinstance(entry, dict):
            raise ValueError(f"Missing structured entry for {ticker}")
        try:
            item = TradeInsightItem(
                regime_label=str(
                    entry.get("regime_label")
                    or entry.get("stock_rating")
                    or "Neutral / Range-Bound"
                ),
                technical_summary=str(
                    entry.get("technical_summary") or entry.get("stock_thesis") or ""
                ),
                options_mechanic=str(
                    entry.get("options_mechanic")
                    or entry.get("options_strategy")
                    or "Study defined-risk mechanics"
                ),
                options_rationale=str(
                    entry.get("options_rationale") or entry.get("options_thesis") or ""
                ),
            )
        except ValidationError as exc:
            raise ValueError(f"Invalid schema for {ticker}: {exc}") from exc
        if not item.technical_summary:
            raise ValueError(f"Empty summary for {ticker}")
        validated[ticker] = item.model_dump()

    validated["disclaimer"] = EDUCATIONAL_DISCLAIMER
    return validated


def generate_trade_ideas(market_data: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Generate educational regime summaries via Gemini -> Groq -> Algorithmic waterfall."""
    if not market_data:
        return {"disclaimer": EDUCATIONAL_DISCLAIMER, "provider_used": "algorithmic"}

    settings = get_settings()
    safe_data = _sanitize_market_data_for_prompt(market_data)
    tickers = list(safe_data.keys())

    prompt = (
        "You are an objective quantitative market educator summarizing technical indicator "
        "snapshots. Do NOT output imperative Buy/Sell investment advice. Instead classify each "
        "ticker into an educational regime label from: 'Bullish Momentum', "
        "'Constructive / Pullback Watch', 'Neutral / Range-Bound', 'Cautious / Weakness', "
        "or 'Bearish Pressure'.\n\n"
        f"Sanitized Market Metrics:\n{json.dumps(safe_data, indent=2)}\n\n"
        "Return ONLY valid JSON where each ticker key maps to an object with exact keys:\n"
        '- "regime_label": one of the five labels above\n'
        '- "technical_summary": 2 objective sentences grounded strictly in the provided '
        "RSI, MACD, SMA, ADX, volatility, and earnings metrics\n"
        '- "options_mechanic": an educational defined-risk options concept to study '
        '(e.g., "Bull Call Spread Study", "Iron Condor Study", '
        '"Avoid Short-Dated Options Pre-Earnings")\n'
        '- "options_rationale": 1 concise sentence tying the concept to volatility '
        "percentile, trend strength, or earnings proximity."
    )

    if settings.gemini_api_key:
        for model_name in _gemini_model_chain():
            try:
                raw = _call_gemini_text(prompt, json_mode=True, model_name=model_name)
                validated = _validate_llm_ideas(raw, tickers)
                validated["provider_used"] = "gemini"
                validated["model_used"] = model_name
                return validated
            except Exception as exc:
                logger.warning(
                    "Gemini trade narration (%s) failed (%s); trying next fallback",
                    model_name,
                    type(exc).__name__,
                )

    if settings.groq_api_key:
        try:
            raw = _call_groq_text(
                prompt,
                system_prompt=(
                    "You are an objective quantitative educator that outputs only valid JSON."
                ),
                json_mode=True,
            )
            validated = _validate_llm_ideas(raw, tickers)
            validated["provider_used"] = "groq"
            validated["model_used"] = settings.groq_model
            return validated
        except Exception as exc:
            logger.warning(
                "Groq trade narration failed (%s); falling back to algorithmic engine",
                type(exc).__name__,
            )

    return get_algorithmic_ideas(market_data)
