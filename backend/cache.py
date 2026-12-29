"""Lightweight cache and rate-limiter abstractions (in-memory + optional Upstash Redis REST)."""

from __future__ import annotations

import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from typing import Any

import httpx

from backend.config import get_settings

logger = logging.getLogger("omniquant.cache")


class CacheBackend(ABC):
    """Key-value JSON cache with TTL semantics."""

    @abstractmethod
    def get(self, key: str) -> Any | None:
        raise NotImplementedError

    @abstractmethod
    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete(self, key: str) -> None:
        raise NotImplementedError


class InMemoryTTLCache(CacheBackend):
    """Thread-safe bounded in-memory TTL cache for local and single-worker deployments."""

    def __init__(self, max_entries: int = 512) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._store: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return None
            expires_at, value = item
            if expires_at <= now:
                self._store.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        now = time.monotonic()
        with self._lock:
            if len(self._store) >= self._max_entries:
                expired = [k for k, (exp, _) in self._store.items() if exp <= now]
                for k in expired:
                    self._store.pop(k, None)
                if len(self._store) >= self._max_entries:
                    oldest_key = min(self._store, key=lambda k: self._store[k][0])
                    self._store.pop(oldest_key, None)
            self._store[key] = (now + ttl_seconds, value)

    def delete(self, key: str) -> None:
        with self._lock:
            self._store.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


class UpstashRedisCache(CacheBackend):
    """Serverless-friendly Upstash Redis REST cache (falls back cleanly on transient errors)."""

    def __init__(
        self,
        rest_url: str,
        rest_token: str,
        fallback: CacheBackend | None = None,
    ) -> None:
        self._url = rest_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {rest_token}"}
        self._fallback = fallback or InMemoryTTLCache()
        self._timeout = 2.0

    def _command(self, cmd: list[str]) -> Any | None:
        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(self._url, headers=self._headers, json=cmd)
                resp.raise_for_status()
                return resp.json().get("result")
        except Exception as exc:
            logger.warning(
                "Upstash Redis command failed (%s); using fallback cache",
                type(exc).__name__,
            )
            return None

    def get(self, key: str) -> Any | None:
        raw = self._command(["GET", key])
        if raw is None:
            return self._fallback.get(key)
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return None

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        self._fallback.set(key, value, ttl_seconds)
        try:
            payload = json.dumps(value)
        except (TypeError, ValueError):
            logger.warning("Skipping Redis cache set for non-JSON value: %s", key)
            return
        self._command(["SET", key, payload, "EX", str(int(ttl_seconds))])

    def delete(self, key: str) -> None:
        self._fallback.delete(key)
        self._command(["DEL", key])


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter (with optional Upstash fixed-window)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        if limit <= 0:
            return True, 0

        settings = get_settings()
        if settings.has_upstash:
            allowed, retry = self._allow_upstash(
                settings.upstash_redis_rest_url,
                settings.upstash_redis_rest_token,
                key,
                limit,
                window_seconds,
            )
            if allowed is not None:
                return allowed, retry

        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._hits.get(key)
            if dq is None:
                dq = deque()
                self._hits[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            # Opportunistic cleanup to bound memory usage
            if len(self._hits) > 4096:
                stale = [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._hits.pop(k, None)
            return True, 0

    @staticmethod
    def _allow_upstash(
        rest_url: str,
        rest_token: str,
        key: str,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool | None, int]:
        bucket = int(time.time() // window_seconds)
        redis_key = f"rl:{key}:{bucket}"
        headers = {"Authorization": f"Bearer {rest_token}"}
        try:
            with httpx.Client(timeout=1.5) as client:
                resp = client.post(
                    f"{rest_url}/pipeline",
                    headers=headers,
                    json=[["INCR", redis_key], ["EXPIRE", redis_key, str(window_seconds)]],
                )
                resp.raise_for_status()
                results = resp.json()
                count = int(results[0]["result"])
                if count > limit:
                    retry_after = max(1, window_seconds - int(time.time() % window_seconds))
                    return False, retry_after
                return True, 0
        except Exception as exc:
            logger.warning(
                "Upstash rate limiter failed (%s); using in-memory limiter",
                type(exc).__name__,
            )
            return None, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_cache_instance: CacheBackend | None = None
_cache_lock = threading.Lock()
_rate_limiter = SlidingWindowRateLimiter()


def get_cache() -> CacheBackend:
    """Return singleton cache backend configured from environment."""
    global _cache_instance
    if _cache_instance is None:
        with _cache_lock:
            if _cache_instance is None:
                settings = get_settings()
                if settings.has_upstash:
                    _cache_instance = UpstashRedisCache(
                        settings.upstash_redis_rest_url,
                        settings.upstash_redis_rest_token,
                    )
                else:
                    _cache_instance = InMemoryTTLCache()
    return _cache_instance


def get_rate_limiter() -> SlidingWindowRateLimiter:
    return _rate_limiter
