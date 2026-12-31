"""Centralized configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, min_val: int = 1) -> int:
    if value is None or not value.strip():
        return default
    try:
        return max(min_val, int(value.strip()))
    except ValueError:
        return default


def _parse_float(value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _parse_origins(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        origins = [
            "http://localhost:8001",
            "http://127.0.0.1:8001",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    else:
        origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip() and o.strip() != "*"]

    # Auto-allow Vercel production & preview deployment origins when running on Vercel.
    for env_key in ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        host = os.getenv(env_key, "").strip().removeprefix("https://").removeprefix("http://")
        host = host.rstrip("/")
        if host:
            candidate = f"https://{host}"
            if candidate not in origins:
                origins.append(candidate)

    # Never combine wildcard '*' with allow_credentials=True.
    return origins


@dataclass(frozen=True)
class Settings:
    app_name: str = "OmniQuant Quantitative Suite"
    app_version: str = "2.0.0"
    log_level: str = field(default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").upper())
    enable_local_static: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("ENABLE_LOCAL_STATIC"), default=True)
    )

    # CORS
    allowed_origins: list[str] = field(
        default_factory=lambda: _parse_origins(os.getenv("ALLOWED_ORIGINS"))
    )

    # Rate limits (per IP per minute)
    rate_limit_per_minute: int = field(
        default_factory=lambda: _parse_int(os.getenv("RATE_LIMIT_PER_MINUTE"), 60)
    )
    rate_limit_ai_per_minute: int = field(
        default_factory=lambda: _parse_int(os.getenv("RATE_LIMIT_AI_PER_MINUTE"), 15)
    )

    # Upstash Redis REST (optional distributed cache & rate limiting)
    upstash_redis_rest_url: str = field(
        default_factory=lambda: os.getenv("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
    )
    upstash_redis_rest_token: str = field(
        default_factory=lambda: os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
    )

    # Market data
    market_data_timeout_seconds: float = field(
        default_factory=lambda: _parse_float(os.getenv("MARKET_DATA_TIMEOUT_SECONDS"), 10.0)
    )
    market_cache_ttl_intraday_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("MARKET_CACHE_TTL_INTRADAY_SECONDS"), 900)
    )
    market_cache_ttl_eod_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("MARKET_CACHE_TTL_EOD_SECONDS"), 86400)
    )
    max_data_workers: int = field(
        default_factory=lambda: _parse_int(os.getenv("MAX_DATA_WORKERS"), 6)
    )
    enable_nse_remote_master: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("ENABLE_NSE_REMOTE_MASTER"), default=False)
    )

    # Regional default risk-free rates (annualized decimals)
    default_risk_free_rate_usd: float = field(
        default_factory=lambda: _parse_float(os.getenv("DEFAULT_RISK_FREE_RATE_USD"), 0.0425)
    )
    default_risk_free_rate_inr: float = field(
        default_factory=lambda: _parse_float(os.getenv("DEFAULT_RISK_FREE_RATE_INR"), 0.0675)
    )

    # LLM settings
    gemini_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-helium").strip()
    )
    gemini_fallback_model: str = field(
        default_factory=lambda: os.getenv("GEMINI_FALLBACK_MODEL", "gemini-4-hydrogen").strip()
    )
    groq_model: str = field(
        default_factory=lambda: os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()
    )
    llm_timeout_seconds: float = field(
        default_factory=lambda: _parse_float(os.getenv("LLM_TIMEOUT_SECONDS"), 12.0)
    )

    @property
    def gemini_api_key(self) -> str:
        return (
            os.getenv("GEMINI_API_KEY", "").strip()
            or os.getenv("GOOGLE_API_KEY", "").strip()
        )

    @property
    def groq_api_key(self) -> str:
        return os.getenv("GROQ_API_KEY", "").strip()

    @property
    def has_upstash(self) -> bool:
        return bool(self.upstash_redis_rest_url and self.upstash_redis_rest_token)

    def default_risk_free_rate(self, currency: str) -> float:
        if currency.upper() == "INR":
            return self.default_risk_free_rate_inr
        return self.default_risk_free_rate_usd


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (call cache_clear() in tests after changing env)."""
    return Settings()
