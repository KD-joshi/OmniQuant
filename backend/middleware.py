"""Structured JSON logging, security headers, correlation IDs, rate limiting, and NaN sanitization."""

from __future__ import annotations

import json
import logging
import math
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from backend.cache import get_rate_limiter

logger = logging.getLogger("omniquant.http")

CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


class JsonLogFormatter(logging.Formatter):
    """Compact structured JSON log formatter."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = request_id
        for attr in ("method", "path", "status_code", "duration_ms", "client_ip"):
            val = getattr(record, attr, None)
            if val is not None:
                payload[attr] = val
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if not any(isinstance(h.formatter, JsonLogFormatter) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        root.handlers = [handler]
    root.setLevel(getattr(logging, level.upper(), logging.INFO))


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class RequestContextAndSecurityMiddleware(BaseHTTPMiddleware):
    """Attach correlation IDs, structured request logging, and strict security headers."""

    async def dispatch(self, request: Request, call_next) -> Response:
        req_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = req_id
        start = time.perf_counter()

        response = await call_next(request)
        duration_ms = round((time.perf_counter() - start) * 1000.0, 2)

        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = CSP_POLICY

        if request.url.path != "/api/ping":
            logger.info(
                "http_request",
                extra={
                    "request_id": req_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                    "client_ip": get_client_ip(request),
                },
            )
        return response


def enforce_rate_limit(request: Request, bucket: str, limit_per_minute: int) -> None:
    ip = get_client_ip(request)
    allowed, retry_after = get_rate_limiter().allow(f"{bucket}:{ip}", limit=limit_per_minute, window_seconds=60)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded. Please wait before retrying.",
            headers={"Retry-After": str(retry_after)},
        )


def sanitize_for_json(value: Any) -> Any:
    """Recursively replace non-finite floats (NaN, Inf, -Inf) with None to guarantee RFC-valid JSON."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value
    if isinstance(value, dict):
        return {str(k): sanitize_for_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_for_json(v) for v in value]
    # Handle numpy scalars gracefully if any slip through
    item_fn = getattr(value, "item", None)
    if callable(item_fn):
        try:
            return sanitize_for_json(item_fn())
        except Exception:
            return str(value)
    return value
