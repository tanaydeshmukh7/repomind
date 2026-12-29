from __future__ import annotations

import hmac
import logging
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Mapping, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import get_settings

security_logger = logging.getLogger("repomind.security")

_SENSITIVE_HEADERS = {"authorization", "x-api-key", "apikey", "cookie", "set-cookie"}
_EXEMPT_PATHS = {"/api/health"}


def redact_headers(headers: Mapping[str, str]) -> Dict[str, str]:
    """Return a copy of headers with credentials and sensitive tokens redacted."""
    return {
        k: ("[REDACTED]" if k.lower() in _SENSITIVE_HEADERS else v)
        for k, v in headers.items()
    }


def constant_time_token_match(provided: str, expected: str) -> bool:
    """Compare bearer tokens using constant-time hmac.compare_digest."""
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def extract_bearer_token(auth_header: str) -> str:
    raw = (auth_header or "").strip()
    if not raw:
        return ""
    parts = raw.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


class InMemoryRateLimiter:
    """
    Sliding-window per-client rate limiter.

    LIMITATION: State is process-local (in-memory only). For multi-worker or
    distributed production deployments, replace with a shared store (e.g. Redis).
    """

    def __init__(self) -> None:
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, client_key: str, limit_per_min: int) -> Tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        if limit_per_min <= 0:
            return True, 0
        now = time.monotonic()
        window_start = now - 60.0
        bucket = self._hits[client_key]
        while bucket and bucket[0] <= window_start:
            bucket.popleft()
        if len(bucket) >= limit_per_min:
            retry_after = max(1, int(60.0 - (now - bucket[0])) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0

    def reset(self) -> None:
        self._hits.clear()


rate_limiter = InMemoryRateLimiter()


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        return forwarded.split(",", 1)[0].strip()
    return request.client.host if request.client else "unknown"


class SecurityMiddleware(BaseHTTPMiddleware):
    """
    Applies optional bearer auth (mandatory in production/deployed mode, failing closed
    if API_AUTH_TOKEN is missing) and process-local per-client rate limiting.

    NOTE: This provides single-token API protection only — it does NOT implement
    multi-tenant user/blackboard isolation. Do not treat single-token auth as full
    multi-tenant production authorization.
    """

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS" or path in _EXEMPT_PATHS or not path.startswith("/api/"):
            return await call_next(request)

        settings = get_settings()
        client_ip = get_client_ip(request)

        # 1. Fail closed in production/deployed mode when API_AUTH_TOKEN is absent
        if settings.is_production and not settings.auth_configured:
            security_logger.error(
                "security_event=auth_misconfigured path=%s client=%s mode=%s",
                path,
                client_ip,
                settings.repo_mind_mode,
            )
            return JSONResponse(
                status_code=503,
                content={"detail": "Server authentication is not configured for production mode."},
            )

        # 2. Enforce bearer token when configured (always required in production)
        if settings.auth_configured:
            provided = extract_bearer_token(request.headers.get("authorization", ""))
            if not constant_time_token_match(provided, settings.api_auth_token.strip()):
                security_logger.warning(
                    "security_event=auth_denied path=%s client=%s method=%s",
                    path,
                    client_ip,
                    request.method,
                )
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Authentication required."},
                    headers={"WWW-Authenticate": "Bearer"},
                )

        # 3. Process-local per-client rate limit
        allowed, retry_after = rate_limiter.check(client_ip, settings.api_rate_limit_per_min)
        if not allowed:
            security_logger.warning(
                "security_event=rate_limited path=%s client=%s retry_after=%d",
                path,
                client_ip,
                retry_after,
            )
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Please retry later."},
                headers={"Retry-After": str(retry_after)},
            )

        return await call_next(request)
