"""Strict Pydantic v2 request/response schemas with DoS bounds and ticker validation."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TICKER_PATTERN = re.compile(r"^[A-Z0-9.^&=-]{1,18}$")
ISIN_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{10}$")


def _validate_ticker(value: str) -> str:
    cleaned = value.strip().upper()
    if not TICKER_PATTERN.match(cleaned):
        raise ValueError(f"Invalid ticker symbol: '{value[:24]}'")
    return cleaned


class SimulationRequest(BaseModel):
    tickers: list[str] = Field(default_factory=list, max_length=25)
    ticker_amounts: dict[str, float] | None = None
    currency: Literal["USD", "INR"] = "USD"
    initial_investment: float = Field(default=10000.0, gt=0.0, le=1e12)
    num_simulations: int = Field(default=2000, ge=100, le=20_000)
    num_days: int = Field(default=252, ge=1, le=756)
    var_percentile: float = Field(default=5.0, gt=0.0, lt=50.0)
    model: Literal["gbm", "student_t", "bootstrap"] = "gbm"
    drift_model: Literal["shrinkage", "historical", "risk_free"] = "shrinkage"
    rebalance_mode: Literal[
        "buy_and_hold", "rebalanced_monthly", "rebalanced_daily"
    ] = "buy_and_hold"
    risk_free_rate: float | None = Field(default=None, ge=-0.05, le=0.25)
    seed: int | None = Field(default=None, ge=0, le=2_147_483_647)
    antithetic: bool = True
    student_t_df: float = Field(default=5.0, ge=3.0, le=30.0)
    lookback_days: int = Field(default=252, ge=30, le=1260)
    prefer_nse: bool = False

    @field_validator("tickers")
    @classmethod
    def check_tickers(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(_validate_ticker(t) for t in v if t and t.strip()))

    @field_validator("ticker_amounts")
    @classmethod
    def check_ticker_amounts(cls, v: dict[str, float] | None) -> dict[str, float] | None:
        if v is None:
            return None
        if len(v) > 25:
            raise ValueError("Maximum 25 holdings supported per simulation.")
        cleaned: dict[str, float] = {}
        for raw_t, amt in v.items():
            t = _validate_ticker(raw_t)
            val = float(amt)
            if not (math.isfinite(val) and val > 0 and val <= 1e12):
                raise ValueError(f"Amount for '{t}' must be a finite number in (0, 1e12].")
            cleaned[t] = cleaned.get(t, 0.0) + val
        return cleaned

    @model_validator(mode="after")
    def ensure_has_assets(self) -> SimulationRequest:
        if not self.tickers and not self.ticker_amounts:
            raise ValueError("Must provide at least one ticker.")
        if self.ticker_amounts:
            self.tickers = list(self.ticker_amounts.keys())
        elif len(self.tickers) > 25:
            raise ValueError("Maximum 25 tickers supported per simulation.")
        return self


class AdviceRequest(BaseModel):
    tickers: list[str] = Field(min_length=1, max_length=25)
    initial_investment: float = Field(gt=0.0, le=1e12)
    expected_value: float = Field(ge=0.0, le=1e15)
    floor_value: float = Field(ge=0.0, le=1e15)
    var_loss: float = Field(le=1e15)
    cvar_loss: float | None = Field(default=None, le=1e15)
    var_percentile: float = Field(gt=0.0, lt=50.0)
    num_days: int = Field(default=252, ge=1, le=756)
    currency: Literal["USD", "INR"] = "USD"
    model: Literal["gbm", "student_t", "bootstrap"] = "gbm"
    annualized_volatility_pct: float | None = Field(default=None, ge=0.0, le=1000.0)
    prob_loss_pct: float | None = Field(default=None, ge=0.0, le=100.0)

    @field_validator("tickers")
    @classmethod
    def check_tickers(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(_validate_ticker(t) for t in v if t and t.strip()))


class OptionsRequest(BaseModel):
    ticker: str
    strike_price: float = Field(gt=0.0, le=1e9)
    days_to_expiry: int = Field(ge=0, le=1825)
    volatility_override: float | None = Field(default=None, gt=0.001, le=5.0)
    risk_free_rate: float | None = Field(default=None, ge=-0.05, le=0.25)
    dividend_yield: float = Field(default=0.0, ge=0.0, le=0.5)
    option_style: Literal["auto", "european", "american"] = "auto"
    prefer_nse: bool = False

    @field_validator("ticker")
    @classmethod
    def check_ticker(cls, v: str) -> str:
        return _validate_ticker(v)


class ImpliedVolRequest(BaseModel):
    ticker: str
    strike_price: float = Field(gt=0.0, le=1e9)
    days_to_expiry: int = Field(ge=1, le=1825)
    market_price: float = Field(gt=0.0, le=1e9)
    option_type: Literal["call", "put"] = "call"
    risk_free_rate: float | None = Field(default=None, ge=-0.05, le=0.25)
    dividend_yield: float = Field(default=0.0, ge=0.0, le=0.5)
    option_style: Literal["auto", "european", "american"] = "auto"
    prefer_nse: bool = False

    @field_validator("ticker")
    @classmethod
    def check_ticker(cls, v: str) -> str:
        return _validate_ticker(v)


class StrategyLeg(BaseModel):
    option_type: Literal["call", "put", "stock"]
    side: Literal["long", "short"]
    strike: float = Field(gt=0.0, le=1e9)
    qty: float = Field(default=1.0, gt=0.0, le=1000.0)
    premium_override: float | None = Field(default=None, ge=0.0, le=1e9)


class OptionsStrategyRequest(BaseModel):
    ticker: str
    days_to_expiry: int = Field(ge=0, le=1825)
    preset: Literal[
        "custom",
        "long_call",
        "long_put",
        "bull_call_spread",
        "bear_put_spread",
        "long_straddle",
        "long_strangle",
        "iron_condor",
        "covered_call",
    ] = "iron_condor"
    legs: list[StrategyLeg] | None = Field(default=None, max_length=8)
    volatility_override: float | None = Field(default=None, gt=0.001, le=5.0)
    risk_free_rate: float | None = Field(default=None, ge=-0.05, le=0.25)
    dividend_yield: float = Field(default=0.0, ge=0.0, le=0.5)
    prefer_nse: bool = False

    @field_validator("ticker")
    @classmethod
    def check_ticker(cls, v: str) -> str:
        return _validate_ticker(v)


class TradeIdeasRequest(BaseModel):
    tickers: list[str] = Field(min_length=1, max_length=25)
    prefer_nse: bool = False
    include_ai: bool = False

    @field_validator("tickers")
    @classmethod
    def check_tickers(cls, v: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(_validate_ticker(t) for t in v if t and t.strip()))
        if not cleaned:
            raise ValueError("Must provide at least one valid ticker.")
        return cleaned


class NarrateIdeasRequest(BaseModel):
    tickers: list[str] = Field(min_length=1, max_length=25)
    market_data: dict[str, dict[str, Any]]

    @field_validator("tickers")
    @classmethod
    def check_tickers(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(_validate_ticker(t) for t in v if t and t.strip()))


class SymbolResolveItem(BaseModel):
    raw: str = Field(default="", max_length=120)
    isin: str | None = Field(default=None, max_length=20)

    @field_validator("isin")
    @classmethod
    def clean_isin(cls, v: str | None) -> str | None:
        if not v:
            return None
        cleaned = v.strip().upper()
        return cleaned if ISIN_PATTERN.match(cleaned) else None


class SymbolResolveRequest(BaseModel):
    items: list[SymbolResolveItem] = Field(min_length=1, max_length=100)
    prefer_indian: bool = True


# ---- LLM Output Validation Schemas ----

REGIME_LABELS = Literal[
    "Bullish Momentum",
    "Constructive / Pullback Watch",
    "Neutral / Range-Bound",
    "Cautious / Weakness",
    "Bearish Pressure",
]


class TradeInsightItem(BaseModel):
    regime_label: str = Field(max_length=80)
    technical_summary: str = Field(max_length=600)
    options_mechanic: str = Field(max_length=120)
    options_rationale: str = Field(max_length=400)
    # Kept as clear educational aliases so UI remains intuitive
    stock_rating: str = Field(default="Neutral / Range-Bound", max_length=80)
    stock_thesis: str = Field(default="", max_length=600)
    options_strategy: str = Field(default="", max_length=120)
    options_thesis: str = Field(default="", max_length=400)

    @model_validator(mode="after")
    def sync_aliases(self) -> TradeInsightItem:
        if not self.stock_thesis:
            self.stock_thesis = self.technical_summary
        if not self.options_strategy:
            self.options_strategy = self.options_mechanic
        if not self.options_thesis:
            self.options_thesis = self.options_rationale
        if self.stock_rating in ("Buy", "Strong Buy"):
            self.stock_rating = "Bullish Momentum"
        elif self.stock_rating in ("Sell", "Strong Sell"):
            self.stock_rating = "Bearish Pressure"
        elif self.stock_rating == "Hold":
            self.stock_rating = "Neutral / Range-Bound"
        else:
            self.stock_rating = self.regime_label
        return self
