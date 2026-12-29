"""Pluggable market data provider with caching, parallelism, FX, and calendar alignment."""

from __future__ import annotations

import logging
import math
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

from backend.cache import CacheBackend, get_cache
from backend.config import get_settings
from backend.symbol_master import CROSS_LISTED_BASE_SYMBOLS, get_symbol_master

logger = logging.getLogger("omniquant.data")

CRYPTO_SUFFIXES = ("-USD", "-INR", "-EUR", "-GBP", "-USDT")


def infer_currency_from_ticker(ticker: str) -> str:
    """Fast exchange-suffix currency inference without invoking slow Yahoo .info endpoints."""
    t = ticker.upper().strip()
    if t.endswith((".NS", ".BO")) or t.startswith(("^NSE", "^BSE", "^CNX")) or t.endswith("-INR"):
        return "INR"
    if t.endswith((".L",)):
        return "GBP"
    if t.endswith((".PA", ".DE", ".AS", ".MI", ".MC", "-EUR")):
        return "EUR"
    if t.endswith((".T",)):
        return "JPY"
    if t.endswith((".HK",)):
        return "HKD"
    if t.endswith((".TO",)):
        return "CAD"
    return "USD"


def is_crypto_ticker(ticker: str) -> bool:
    t = ticker.upper().strip()
    return t.endswith(CRYPTO_SUFFIXES)


def _extract_ohlcv_df(raw: pd.DataFrame) -> pd.DataFrame:
    """Normalize yfinance download output (handles pandas MultiIndex columns cleanly)."""
    if raw is None or raw.empty:
        return pd.DataFrame()
    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        # yfinance >= 0.2.50 uses (Price, Ticker) MultiIndex even for single-ticker calls.
        df.columns = df.columns.get_level_values(0)
    # Remove duplicate columns if any
    df = df.loc[:, ~df.columns.duplicated()]
    if "Close" not in df.columns:
        return pd.DataFrame()
    keep = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]
    df = df[keep].dropna(subset=["Close"])
    if df.empty:
        return pd.DataFrame()
    # Ensure tz-naive normalized dates for reliable cross-exchange alignment
    idx = pd.to_datetime(df.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    df.index = idx.normalize()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


def _serialize_df(df: pd.DataFrame) -> dict[str, Any]:
    return {
        "index": [d.strftime("%Y-%m-%d") for d in df.index],
        "columns": list(df.columns),
        "data": [
            [
                None if (v is None or (isinstance(v, float) and not math.isfinite(v))) else float(v)
                for v in row
            ]
            for row in df.to_numpy()
        ],
    }


def _deserialize_df(payload: dict[str, Any]) -> pd.DataFrame:
    idx = pd.to_datetime(payload["index"])
    return pd.DataFrame(payload["data"], index=idx, columns=payload["columns"])


@dataclass
class TickerHistory:
    requested_ticker: str
    resolved_ticker: str
    currency: str
    df: pd.DataFrame
    warnings: list[str] = field(default_factory=list)
    cached: bool = False


class MarketDataProvider(ABC):
    """Abstract interface allowing drop-in replacement of yfinance with licensed feeds."""

    @abstractmethod
    def fetch_history(
        self,
        ticker: str,
        lookback_days: int = 252,
        prefer_nse: bool = False,
    ) -> TickerHistory:
        raise NotImplementedError

    @abstractmethod
    def fetch_many(
        self,
        tickers: list[str],
        lookback_days: int = 252,
        prefer_nse: bool = False,
    ) -> tuple[dict[str, TickerHistory], list[str]]:
        raise NotImplementedError

    @abstractmethod
    def fetch_fx_series(self, base: str, quote: str, lookback_days: int = 252) -> pd.Series:
        raise NotImplementedError

    @abstractmethod
    def fetch_earnings_date(self, ticker: str) -> str | None:
        raise NotImplementedError

    @abstractmethod
    def fetch_option_chain(self, ticker: str, expiry: str | None = None) -> dict[str, Any]:
        raise NotImplementedError


class YFinanceProvider(MarketDataProvider):
    """yfinance implementation with parallel fetching, TTL caching, and collision warnings."""

    def __init__(self, cache: CacheBackend | None = None) -> None:
        self._cache = cache if cache is not None else get_cache()

    def _download_single(self, symbol: str, calendar_days: int) -> pd.DataFrame:
        end_date = datetime.now(UTC).date() + timedelta(days=1)
        start_date = end_date - timedelta(days=calendar_days)
        raw = yf.download(
            symbol,
            start=start_date.isoformat(),
            end=end_date.isoformat(),
            auto_adjust=True,
            progress=False,
            threads=False,
        )
        return _extract_ohlcv_df(raw)

    def _resolve_currency(self, symbol: str) -> str:
        inferred = infer_currency_from_ticker(symbol)
        # Suffix-qualified symbols are unambiguous; avoid extra network calls.
        qualified_suffixes = (
            ".NS", ".BO", ".L", ".PA", ".DE", ".T", ".HK", ".TO", "-USD", "-INR", "-EUR",
        )
        if symbol.upper().endswith(qualified_suffixes):
            return inferred
        if symbol.upper().startswith(("^NSE", "^BSE", "^CNX")):
            return "INR"
        try:
            fast = getattr(yf.Ticker(symbol), "fast_info", None)
            if fast is not None:
                cur = (
                    fast.get("currency")
                    if hasattr(fast, "get")
                    else getattr(fast, "currency", None)
                )
                if isinstance(cur, str) and len(cur) == 3:
                    return cur.upper()
        except Exception as exc:
            logger.debug("fast_info currency lookup failed for %s: %s", symbol, type(exc).__name__)
        return inferred

    def fetch_history(
        self,
        ticker: str,
        lookback_days: int = 252,
        prefer_nse: bool = False,
    ) -> TickerHistory:
        settings = get_settings()
        req = ticker.strip().upper()
        cache_key = f"hist:{req}:{lookback_days}:{int(prefer_nse)}"
        cached_payload = self._cache.get(cache_key)
        if cached_payload is not None:
            return TickerHistory(
                requested_ticker=req,
                resolved_ticker=cached_payload["resolved_ticker"],
                currency=cached_payload["currency"],
                df=_deserialize_df(cached_payload["df"]),
                warnings=list(cached_payload.get("warnings", [])),
                cached=True,
            )

        # Extra calendar buffer for weekends, holidays, and indicator warmup
        calendar_days = int(lookback_days * 1.65) + 45
        has_explicit_qualifier = (
            any(ch in req for ch in (".", "^", "=")) or req.endswith(CRYPTO_SUFFIXES)
        )

        candidates: list[tuple[str, str | None]] = []
        if has_explicit_qualifier:
            candidates.append((req, None))
            if req.endswith(".NS"):
                candidates.append((req[:-3], f"'{req}' unavailable; fell back to '{req[:-3]}'."))
        elif prefer_nse and get_symbol_master().is_known_nse_symbol(req):
            candidates.append((
                f"{req}.NS",
                f"Resolved bare ticker '{req}' to NSE symbol '{req}.NS' (INR).",
            ))
            candidates.append((
                req,
                f"'{req}.NS' unavailable; resolved '{req}' on US/global listing.",
            ))
        else:
            if req in CROSS_LISTED_BASE_SYMBOLS:
                candidates.append((
                    req,
                    f"'{req}' is cross-listed (US ADR in USD vs NSE '{req}.NS' in INR). "
                    f"Used US listing '{req}'. Append '.NS' for NSE.",
                ))
            else:
                candidates.append((req, None))
            if not is_crypto_ticker(req):
                candidates.append((
                    f"{req}.NS",
                    f"'{req}' unavailable directly; auto-resolved to NSE symbol '{req}.NS' (INR).",
                ))

        chosen_symbol = ""
        chosen_df = pd.DataFrame()
        warnings: list[str] = []

        for sym, note in candidates:
            try:
                df = self._download_single(sym, calendar_days)
            except Exception as exc:
                logger.warning("Download failed for candidate %s: %s", sym, type(exc).__name__)
                continue
            if not df.empty and not df["Close"].isna().all():
                chosen_symbol = sym
                chosen_df = df
                if note:
                    warnings.append(note)
                break

        if chosen_df.empty:
            raise ValueError(
                f"Could not fetch historical market data for '{req}'. Verify the ticker symbol."
            )

        currency = self._resolve_currency(chosen_symbol)
        # Keep only slightly more than lookback_days if longer (useful for SMA/ATR warmup)
        ttl = settings.market_cache_ttl_intraday_seconds
        self._cache.set(
            cache_key,
            {
                "resolved_ticker": chosen_symbol,
                "currency": currency,
                "df": _serialize_df(chosen_df),
                "warnings": warnings,
            },
            ttl_seconds=ttl,
        )
        return TickerHistory(
            requested_ticker=req,
            resolved_ticker=chosen_symbol,
            currency=currency,
            df=chosen_df,
            warnings=warnings,
            cached=False,
        )

    def fetch_many(
        self,
        tickers: list[str],
        lookback_days: int = 252,
        prefer_nse: bool = False,
    ) -> tuple[dict[str, TickerHistory], list[str]]:
        if not tickers:
            return {}, []

        settings = get_settings()
        unique_tickers = list(dict.fromkeys(t.strip().upper() for t in tickers if t.strip()))
        workers = min(settings.max_data_workers, len(unique_tickers))
        results: dict[str, TickerHistory] = {}
        errors: list[str] = []

        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(self.fetch_history, t, lookback_days, prefer_nse): t
                for t in unique_tickers
            }
            for future in as_completed(future_map):
                t = future_map[future]
                try:
                    results[t] = future.result(timeout=settings.market_data_timeout_seconds)
                except FuturesTimeoutError:
                    errors.append(f"{t} (timed out)")
                except Exception as exc:
                    errors.append(f"{t} ({exc})")

        # Preserve caller's original order
        ordered = {t: results[t] for t in unique_tickers if t in results}
        return ordered, errors

    def fetch_fx_series(self, base: str, quote: str, lookback_days: int = 252) -> pd.Series:
        """Fetch FX rate series: value of 1 unit of `base` in `quote`."""
        b, q = base.upper().strip(), quote.upper().strip()
        if b == q:
            return pd.Series(dtype=float)

        cache_key = f"fx:{b}:{q}:{lookback_days}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return pd.Series(cached["values"], index=pd.to_datetime(cached["index"]), dtype=float)

        pair = f"{b}{q}=X"
        invert = False
        if (b, q) == ("INR", "USD"):
            pair = "USDINR=X"
            invert = True

        calendar_days = int(lookback_days * 1.65) + 45
        df = self._download_single(pair, calendar_days)
        if df.empty or "Close" not in df.columns:
            raise ValueError(f"Could not fetch FX rate for {b}/{q} ({pair}).")
        series = df["Close"].astype(float).replace(0.0, np.nan).dropna()
        if invert:
            series = 1.0 / series

        ttl = get_settings().market_cache_ttl_intraday_seconds
        self._cache.set(
            cache_key,
            {
                "index": [d.strftime("%Y-%m-%d") for d in series.index],
                "values": [float(v) for v in series.values],
            },
            ttl_seconds=ttl,
        )
        return series

    def fetch_earnings_date(self, ticker: str) -> str | None:
        sym = ticker.upper().strip()
        if is_crypto_ticker(sym) or sym.startswith("^"):
            return None
        cache_key = f"earn:{sym}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached.get("date")

        next_date: str | None = None
        try:
            cal = yf.Ticker(sym).calendar
            if isinstance(cal, dict):
                ed = cal.get("Earnings Date")
                if isinstance(ed, list) and ed:
                    next_date = str(ed[0])[:10]
                elif ed is not None:
                    next_date = str(ed)[:10]
            elif isinstance(cal, pd.DataFrame) and not cal.empty and "Earnings Date" in cal.index:
                val = cal.loc["Earnings Date"].iloc[0]
                if pd.notna(val):
                    next_date = str(val)[:10]
        except Exception:
            next_date = None

        self._cache.set(
            cache_key,
            {"date": next_date},
            ttl_seconds=get_settings().market_cache_ttl_eod_seconds,
        )
        return next_date

    def fetch_option_chain(self, ticker: str, expiry: str | None = None) -> dict[str, Any]:
        sym = ticker.upper().strip()
        cache_key = f"optchain:{sym}:{expiry or 'nearest'}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        tk = yf.Ticker(sym)
        expiries = list(getattr(tk, "options", ()) or ())
        if not expiries:
            raise ValueError(f"No live option chain available for '{sym}'.")

        selected_expiry = expiry if (expiry and expiry in expiries) else expiries[0]
        chain = tk.option_chain(selected_expiry)

        def _clean_chain_rows(df: pd.DataFrame, max_rows: int = 40) -> list[dict[str, Any]]:
            if df is None or df.empty:
                return []
            cols = [
                "strike",
                "lastPrice",
                "bid",
                "ask",
                "impliedVolatility",
                "volume",
                "openInterest",
            ]
            rows: list[dict[str, Any]] = []
            for _, row in df.head(max_rows).iterrows():
                item: dict[str, Any] = {}
                for c in cols:
                    v = row.get(c)
                    if v is None or (isinstance(v, float) and not math.isfinite(v)) or pd.isna(v):
                        item[c] = None
                    else:
                        item[c] = float(v) if c not in ("volume", "openInterest") else int(v)
                rows.append(item)
            return rows

        payload = {
            "ticker": sym,
            "expiries": expiries[:12],
            "selected_expiry": selected_expiry,
            "calls": _clean_chain_rows(chain.calls),
            "puts": _clean_chain_rows(chain.puts),
            "currency": infer_currency_from_ticker(sym),
        }
        self._cache.set(cache_key, payload, ttl_seconds=300)
        return payload


def align_and_convert_prices(
    histories: dict[str, TickerHistory],
    base_currency: str,
    provider: MarketDataProvider,
    lookback_days: int = 252,
    max_ffill_gap: int = 5,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """
    Combine per-ticker Close series into an aligned base-currency DataFrame.

    - Converts mixed currencies (e.g. USD/INR) using historical FX series.
    - Forward-fills market holiday gaps (max `max_ffill_gap` rows) instead of
      dropping every non-overlapping US/Indian holiday.
    - Detects equity (252 trading days/yr) vs crypto (365 days/yr) calendars.
    """
    target_ccy = base_currency.upper().strip()
    warnings: list[str] = []
    fx_rates_used: dict[str, float] = {}
    converted_series: dict[str, pd.Series] = {}

    crypto_flags = [is_crypto_ticker(h.resolved_ticker) for h in histories.values()]
    all_crypto = bool(crypto_flags) and all(crypto_flags)
    trading_days_per_year = 365 if all_crypto else 252
    if any(crypto_flags) and not all_crypto:
        warnings.append(
            "Portfolio mixes 24/7 crypto and equity calendars; "
            "crypto prices are aligned to equity trading days (252/yr)."
        )

    for req_ticker, hist in histories.items():
        warnings.extend(hist.warnings)
        close = hist.df["Close"].astype(float).copy()
        src_ccy = hist.currency.upper()
        if src_ccy != target_ccy:
            try:
                fx = provider.fetch_fx_series(src_ccy, target_ccy, lookback_days=lookback_days)
                if fx.empty:
                    raise ValueError("Empty FX series")
                fx_aligned = fx.reindex(close.index.union(fx.index)).sort_index().ffill().bfill()
                fx_on_dates = fx_aligned.reindex(close.index)
                close = close * fx_on_dates
                fx_rates_used[f"{src_ccy}/{target_ccy}"] = float(fx.iloc[-1])
            except Exception as exc:
                warnings.append(
                    f"Could not convert {req_ticker} from {src_ccy} to {target_ccy} ({exc}); "
                    f"raw {src_ccy} prices were retained."
                )
        converted_series[req_ticker] = close

    prices = pd.DataFrame(converted_series).sort_index()
    # If not all-crypto, align onto weekday/equity sessions (exclude Sat/Sun-only rows)
    if not all_crypto:
        prices = prices[prices.index.dayofweek < 5]

    # Forward-fill short cross-market holiday mismatches, then drop remaining NaNs (e.g. pre-IPO)
    prices = prices.ffill(limit=max_ffill_gap).dropna()

    if len(prices) < 5:
        raise ValueError("Insufficient overlapping historical price data for the selected tickers.")

    if len(prices) > lookback_days + 1:
        prices = prices.iloc[-(lookback_days + 1):]

    if len(prices) < 60:
        warnings.append(
            f"Only {len(prices)} overlapping trading days available (e.g. recent listing); "
            "risk estimates have wider uncertainty."
        )

    latest_date = prices.index[-1].strftime("%Y-%m-%d")
    meta = {
        "data_timestamp": latest_date,
        "lookback_observations": int(len(prices)),
        "trading_days_per_year": trading_days_per_year,
        "currency_base": target_ccy,
        "fx_rates_used": fx_rates_used,
        "warnings": warnings,
        "resolved_tickers": {k: v.resolved_ticker for k, v in histories.items()},
        "ticker_currencies": {k: v.currency for k, v in histories.items()},
    }
    return prices, meta


_default_provider: MarketDataProvider | None = None


def get_market_data_provider() -> MarketDataProvider:
    global _default_provider
    if _default_provider is None:
        _default_provider = YFinanceProvider()
    return _default_provider
