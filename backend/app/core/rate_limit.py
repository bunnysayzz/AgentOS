"""Lightweight in-memory rate limiting middleware.

A sliding-window counter per (route-scope, client IP) with no external
dependencies - safe for single-instance deployments (Render, Docker). For
multi-instance scale-out, swap the window store for an external cache
(a future queue/cache could replace this store).

Limits (configurable via env):

- ``RATE_LIMIT_ENABLED`` (default true)
- ``RATE_LIMIT_AUTH_PER_MIN`` - /auth/* (default 20/min/IP)
- ``RATE_LIMIT_CHAT_PER_MIN`` - /mcp/chat/* (default 60/min/IP)
- ``RATE_LIMIT_GRAPHQL_PER_MIN`` - /graphql (default 300/min/IP)
- ``RATE_LIMIT_DEFAULT_PER_MIN`` - everything else (default 300/min/IP)
- ``TRUSTED_PROXY_HOPS`` - trusted proxies that append to
  X-Forwarded-For (default 1, the Heroku router)

Client IP: X-Forwarded-For is a list each proxy appends to, so entries
on the left can be supplied by the client itself and rotating them must
never mint a fresh rate-limit bucket. Only the entry written by the
last trusted proxy counts: with one trusted hop (Heroku) that is the
rightmost entry, the address the router actually saw. Behind a CDN
plus Heroku set ``TRUSTED_PROXY_HOPS=2`` so the client address the CDN
appended is used. Directly exposed with no proxy, set it to 0 and the
header is ignored entirely. Every limiter (middleware, auth, demo
caps, public forms) resolves the client through :func:`client_ip`.
"""

import ipaddress
import time
from collections import defaultdict, deque
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app.core.config import settings


class RateLimitExceeded(Exception):
    def __init__(self, limit: int):
        self.limit = limit
        super().__init__(f"Rate limit exceeded: {limit} requests per minute")


class _WindowStore:
    """Sliding-window counters keyed by scope:ip."""

    _MAX_KEYS = 10_000

    def __init__(self):
        self._windows: dict[str, deque[float]] = defaultdict(deque)
        self._last_access: dict[str, float] = {}

    def check_and_bump(self, key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()

        # Opportunistic eviction: drop keys untouched for > 2 windows. This
        # keeps memory bounded on long-running public deployments.
        if len(self._windows) >= self._MAX_KEYS:
            stale = [
                k for k, last in self._last_access.items()
                if now - last > window * 2
            ]
            for k in stale:
                self._windows.pop(k, None)
                self._last_access.pop(k, None)
            # Hard cap as a last resort.
            while len(self._windows) >= self._MAX_KEYS:
                oldest = min(self._last_access, key=self._last_access.get)
                self._windows.pop(oldest, None)
                self._last_access.pop(oldest, None)

        self._last_access[key] = now
        dq = self._windows[key]
        while dq and now - dq[0] > window:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        return True

    def clear(self, key: str) -> None:
        self._windows.pop(key, None)
        self._last_access.pop(key, None)


_store = _WindowStore()


def _valid_ip(value: str) -> str | None:
    """Return the canonical IP for one XFF entry, or None if not an IP.

    Accepts the shapes real proxies write: bare IPv4/IPv6, bracketed
    IPv6, and IPv4 with a port. Anything else is not an address a
    trusted proxy saw, so it never becomes a bucket key.
    """
    candidate = (value or "").strip().strip('"')
    if not candidate:
        return None
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    else:
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            pass
        # IPv4:port, as some proxies append it.
        host, sep, port = candidate.rpartition(":")
        if sep and port.isdigit():
            candidate = host
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def client_ip(request: Request) -> str:
    """The client address a trusted proxy saw, never a client claim.

    With ``TRUSTED_PROXY_HOPS`` trusted proxies appending to
    X-Forwarded-For, the real client sits that many entries from the
    right; everything left of it may be client-supplied. A missing,
    short, or malformed header falls back to the socket peer, so a
    spoofed header can only ever share the peer's bucket, never mint
    a new one.
    """
    peer = request.client.host if request.client else None
    try:
        hops = int(getattr(settings, "TRUSTED_PROXY_HOPS", 1))
    except (TypeError, ValueError):
        hops = 1
    if hops > 0:
        forwarded = request.headers.get("x-forwarded-for") or ""
        parts = [p for p in (s.strip() for s in forwarded.split(",")) if p]
        if len(parts) >= hops:
            ip = _valid_ip(parts[-hops])
            if ip:
                return ip
    return _valid_ip(peer or "") or peer or "unknown"


# Backwards-compatible private name.
_client_ip = client_ip


def _scope(path: str) -> str:
    if path.startswith("/api/v1/auth"):
        return "auth"
    if path.startswith("/api/v1/mcp/chat"):
        return "chat"
    if path.startswith("/graphql"):
        return "graphql"
    return "default"


def _limit_for(scope: str) -> int:
    if scope == "auth":
        return max(getattr(settings, "RATE_LIMIT_AUTH_PER_MIN", 20), 1)
    if scope == "chat":
        return max(getattr(settings, "RATE_LIMIT_CHAT_PER_MIN", 60), 1)
    if scope == "graphql":
        return max(getattr(settings, "RATE_LIMIT_GRAPHQL_PER_MIN", 300), 1)
    return max(getattr(settings, "RATE_LIMIT_DEFAULT_PER_MIN", 300), 1)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Enforce per-IP sliding-window limits on API routes."""

    def __init__(self, app: ASGIApp):
        super().__init__(app)
        self.enabled = bool(getattr(settings, "RATE_LIMIT_ENABLED", True))

    async def dispatch(self, request: Request, call_next: Callable):
        if self.enabled and request.url.path.startswith(("/api/v1", "/graphql")):
            ip = client_ip(request)
            scope = _scope(request.url.path)
            limit = _limit_for(scope)
            if not _store.check_and_bump(f"{scope}:{ip}", limit):
                return JSONResponse(
                    status_code=429,
                    content={
                        "detail": f"Too many requests. Limit is {limit} requests per minute. Please slow down.",
                    },
                    headers={"Retry-After": "60"},
                )
        return await call_next(request)


def reset_rate_limits() -> None:
    """Clear all windows (used in tests)."""
    _store._windows.clear()  # noqa: SLF001
    _store._last_access.clear()  # noqa: SLF001


def check_scoped_limit(key: str, limit: int, window: float = 60.0) -> bool:
    """Sliding-window check for one endpoint scope (e.g. ``form:<ip>``).

    Public endpoints with their own, tighter limit than the middleware's
    per-scope default use this directly in the handler. Returns False
    when the caller is over the limit. ``window`` is in seconds, for
    slow limits like a few password resets an hour.
    """
    return _store.check_and_bump(key, limit, window=window)
