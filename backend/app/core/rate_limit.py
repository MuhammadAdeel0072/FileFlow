"""Rate limiting (Stage 4 Phase 1) — Redis-backed fixed-window counters.

Rules enforced here (the API layer only attaches the dependencies):

- One Redis, never in-memory counters: the limiter runs against the
  ``redis-py`` client for ``settings.redis_url`` (the same Redis that
  backs Celery). Keys carry the ``ff:rl:`` prefix so they never collide
  with Celery broker/result keys on the same DB.
- Fixed-window counter, atomic via a single Lua script: ``INCR`` the
  key, ``EXPIRE`` it when the count is 1. The script executes as one
  Redis command, so concurrent requests cannot race past the limit.
  Fixed window (not sliding) is a deliberate choice: these limits are
  abuse ceilings, not billing, and the known boundary-burst caveat (up
  to 2x the limit across a window edge) is acceptable for that purpose.
- Fail closed: any Redis failure raises HTTP 503 (never a silent
  pass-through, never an in-memory fallback). Any ``redis.RedisError``
  (connection, timeout, or other Redis failures — not just the two
  subclasses) fails closed.
  Health endpoints do not use the limiter, so liveness probes still
  answer during a Redis outage.
- IP identification: the direct peer IP (``request.client.host``)
  unless the peer is in ``settings.trusted_proxies`` (CIDRs), in which
  case the leftmost ``X-Forwarded-For`` entry is used. The default is
  NO trusted proxies — forwarded headers are never trusted until a
  properly configured reverse proxy exists (Anti's decision, 2026-11-23).
- No leakage: every 429 carries the same generic body, never naming
  the scope, identifier, or account. Email-dimension keys use the
  SHA-256 of the normalised email — the plaintext address is never
  stored in Redis or returned in a header.
"""

from __future__ import annotations

import hashlib
import ipaddress
import time

import redis
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session as DBSession

from app.core.config import settings
from app.core.security import get_current_user, get_optional_user
from app.models import User

_RATE_LIMIT_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""

_TOO_MANY_MSG = "Too many requests. Please try again later."
_UNAVAILABLE_MSG = "Service temporarily unavailable. Please try again shortly."
_UNAVAILABLE_RETRY_AFTER = 30

# ---------------------------------------------------------------------------
# Client lifecycle — one client for the process, created lazily.
# ---------------------------------------------------------------------------

_client: redis.Redis | None = None
_client_owned = False  # True only when get_client() created it


def set_client(client: redis.Redis | None) -> None:
    """Inject a client (tests inject fakeredis). ``None`` clears it.

    An injected client is not owned by this module: ``close_client()``
    leaves it alone, so a lifespan shutdown inside a test never drops
    the fake client the next test still needs.
    """
    global _client, _client_owned
    _client = client
    _client_owned = False


def get_client() -> redis.Redis:
    """Return the shared client, creating it from settings on first use.

    Creating the client does not open a connection (redis-py connects
    lazily), so a dead Redis does not fail startup — the first command
    fails instead, and the limiter turns that into a 503 (fail closed).
    """
    global _client, _client_owned
    if _client is None:
        _client = redis.Redis.from_url(
            settings.redis_url, decode_responses=True
        )
        _client_owned = True
    return _client


def close_client() -> None:
    """Close the shared client (lifespan shutdown); safe to call twice.

    Only a client this module created is closed and cleared — an
    injected (test) client is left untouched.
    """
    global _client, _client_owned
    if _client is not None and _client_owned:
        try:
            _client.close()
        except Exception:
            pass
        _client = None
        _client_owned = False


# ---------------------------------------------------------------------------
# IP identification
# ---------------------------------------------------------------------------

def get_client_ip(request: Request) -> str:
    """Direct peer IP, unless the peer is a configured trusted proxy.

    Only when the peer IP matches ``settings.trusted_proxies`` (CIDRs)
    is the leftmost ``X-Forwarded-For`` entry used. With the default
    empty list, forwarded headers are never trusted — Anti's decision:
    no reverse proxy is configured yet, so the peer IP is the only
    trustworthy value.
    """
    peer = request.client.host if request.client is not None else "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded or not settings.trusted_proxies:
        return peer
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    for entry in settings.trusted_proxies:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if peer_ip in network:
            first = forwarded.split(",")[0].strip()
            return first or peer
    return peer


def _email_key(email: str) -> str:
    """SHA-256 of the normalised email — never the plaintext address."""
    normalised = email.strip().lower()
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Core check
# ---------------------------------------------------------------------------

class _Bucket:
    """One (count, reset_epoch) outcome for a single scope."""

    __slots__ = ("scope", "limit", "count", "reset_epoch")

    def __init__(self, scope: str, limit: int, count: int, reset_epoch: int):
        self.scope = scope
        self.limit = limit
        self.count = count
        self.reset_epoch = reset_epoch

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.count)


def _check_once(scope: str, identifier: str, limit: int, window: int) -> _Bucket:
    """Increment one fixed-window counter; return its outcome.

    Raises HTTP 503 on any Redis failure (fail closed). Never returns a
    pass-through on error, and never falls back to in-memory counting.
    """
    now = int(time.time())
    window_epoch = now // window
    reset_epoch = (window_epoch + 1) * window
    key = f"{settings.rate_limit_redis_prefix}{scope}:{identifier}:{window_epoch}"
    try:
        count = int(get_client().eval(_RATE_LIMIT_LUA, 1, key, window))
    except redis.RedisError as exc:
        # RedisError is the base class: ConnectionError and
        # TimeoutError are covered, and so is any other Redis failure
        # (e.g. ResponseError from a misbehaving server) — all fail
        # closed with 503 instead of an unhandled 500 (P1-11).
        raise HTTPException(
            status_code=503,
            detail=_UNAVAILABLE_MSG,
            headers={"Retry-After": str(_UNAVAILABLE_RETRY_AFTER)},
        ) from exc
    return _Bucket(scope, limit, count, reset_epoch)


def _apply_buckets(request: Request, buckets: list[_Bucket]) -> None:
    """Enforce the buckets: raise 429 for the first bucket over its
    limit, otherwise record the tightest bucket's headers on
    ``request.state``.

    The headers are recorded on the request state (not on the injected
    ``Response``) because FastAPI discards the injected response when
    the handler raises an HTTPException (e.g. a 401 login) — the
    ``RateLimitHeadersMiddleware`` copies the recorded headers onto
    the final response, so they survive success AND error responses.
    The 429 itself carries its headers in the exception, which FastAPI
    preserves in the error response."""
    now = int(time.time())
    for bucket in buckets:
        if bucket.count > bucket.limit:
            raise HTTPException(
                status_code=429,
                detail=_TOO_MANY_MSG,
                headers={
                    "Retry-After": str(max(1, bucket.reset_epoch - now)),
                    "X-RateLimit-Limit": str(bucket.limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(bucket.reset_epoch),
                },
            )
    tightest = min(buckets, key=lambda b: b.remaining)
    request.state.rate_limit_headers = {
        "X-RateLimit-Limit": str(tightest.limit),
        "X-RateLimit-Remaining": str(tightest.remaining),
        "X-RateLimit-Reset": str(tightest.reset_epoch),
    }


class RateLimitHeadersMiddleware:
    """Pure-ASGI middleware: copies any ``rate_limit_headers`` recorded
    on the request state onto the outgoing response.

    Pure ASGI (not BaseHTTPMiddleware) so FileResponse downloads stream
    untouched — nothing is buffered. Runs outside the exception
    middleware, so it also covers error responses (401/400) that the
    limiter already counted.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                recorded = scope.get("state", {}).get("rate_limit_headers")
                if recorded:
                    names = {name.lower() for name in recorded}
                    kept = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.decode("latin-1").lower() not in names
                    ]
                    added = [
                        (k.encode("latin-1"), v.encode("latin-1"))
                        for k, v in recorded.items()
                    ]
                    message = {**message, "headers": kept + added}
            await send(message)

        await self.app(scope, receive, send_with_headers)


async def _email_from_body(request: Request) -> str | None:
    """Best-effort email extraction from a JSON body.

    ``request.json()`` is cached by FastAPI, so reading it here does not
    consume the body for the endpoint. Invalid/missing JSON simply means
    "no email bucket" — the endpoint will 422 anyway, and the IP bucket
    still applies.
    """
    try:
        data = await request.json()
    except Exception:
        return None
    if isinstance(data, dict):
        email = data.get("email")
        if isinstance(email, str) and email.strip():
            return email
    return None


# ---------------------------------------------------------------------------
# Per-endpoint dependencies (wired onto the routers by the API modules)
# ---------------------------------------------------------------------------

def limit_register(request: Request) -> None:
    """POST /api/auth/register — per-IP only."""
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "register_ip",
            f"ip:{get_client_ip(request)}",
            settings.rate_limit_register_ip,
            settings.rate_limit_register_ip_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


async def limit_login(request: Request) -> None:
    """POST /api/auth/login — per-IP AND per-email buckets."""
    if not settings.rate_limit_enabled:
        return
    ip = get_client_ip(request)
    buckets = [
        _check_once(
            "login_ip",
            f"ip:{ip}",
            settings.rate_limit_login_ip,
            settings.rate_limit_login_ip_window_seconds,
        )
    ]
    email = await _email_from_body(request)
    if email is not None:
        buckets.append(
            _check_once(
                "login_email",
                f"email:{_email_key(email)}",
                settings.rate_limit_login_email,
                settings.rate_limit_login_email_window_seconds,
            )
        )
    _apply_buckets(request, buckets)


def limit_refresh(request: Request) -> None:
    """POST /api/auth/refresh — per-IP.

    Deviation from the design table ("per user"): the user identity is
    only established by rotating the refresh token, which must happen
    exactly once inside the handler — a pre-handler dependency cannot
    resolve the user without consuming the token. The per-IP limit uses
    the design's number (60/hour), which bounds rotation abuse the
    same way for a single client.
    """
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "refresh_ip",
            f"ip:{get_client_ip(request)}",
            settings.rate_limit_refresh_ip,
            settings.rate_limit_refresh_ip_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


def limit_verify_email(request: Request) -> None:
    """POST /api/auth/verify-email — per-IP only."""
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "verify_ip",
            f"ip:{get_client_ip(request)}",
            settings.rate_limit_verify_ip,
            settings.rate_limit_verify_ip_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


async def limit_forgot_password(request: Request) -> None:
    """POST /api/auth/forgot-password — per-IP AND per-email buckets."""
    if not settings.rate_limit_enabled:
        return
    ip = get_client_ip(request)
    buckets = [
        _check_once(
            "forgot_ip",
            f"ip:{ip}",
            settings.rate_limit_forgot_ip,
            settings.rate_limit_forgot_ip_window_seconds,
        )
    ]
    email = await _email_from_body(request)
    if email is not None:
        buckets.append(
            _check_once(
                "forgot_email",
                f"email:{_email_key(email)}",
                settings.rate_limit_forgot_email,
                settings.rate_limit_forgot_email_window_seconds,
            )
        )
    _apply_buckets(request, buckets)


def limit_reset_password(request: Request) -> None:
    """POST /api/auth/reset-password — per-IP only."""
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "reset_ip",
            f"ip:{get_client_ip(request)}",
            settings.rate_limit_reset_ip,
            settings.rate_limit_reset_ip_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


def limit_upload(
    request: Request,
    user: User | None = Depends(get_optional_user),
) -> None:
    """POST /api/uploads — per-user (authed) or per-IP (guest), PLUS a
    per-IP ceiling that applies to everyone (NAT safety)."""
    if not settings.rate_limit_enabled:
        return
    ip = get_client_ip(request)
    if user is not None:
        buckets = [
            _check_once(
                "upload_user",
                f"u:{user.id}",
                settings.rate_limit_upload_user,
                settings.rate_limit_upload_user_window_seconds,
            )
        ]
    else:
        buckets = [
            _check_once(
                "upload_guest",
                f"ip:{ip}",
                settings.rate_limit_upload_guest,
                settings.rate_limit_upload_guest_window_seconds,
            )
        ]
    buckets.append(
        _check_once(
            "upload_ip",
            f"ip:{ip}",
            settings.rate_limit_upload_ip,
            settings.rate_limit_upload_ip_window_seconds,
        )
    )
    _apply_buckets(request, buckets)


def limit_download(
    request: Request,
    user: User | None = Depends(get_optional_user),
) -> None:
    """GET /api/downloads/{token} — per-user when authed, else per-IP."""
    if not settings.rate_limit_enabled:
        return
    if user is not None:
        buckets = [
            _check_once(
                "download_user",
                f"u:{user.id}",
                settings.rate_limit_download_user,
                settings.rate_limit_download_user_window_seconds,
            )
        ]
    else:
        buckets = [
            _check_once(
                "download_ip",
                f"ip:{get_client_ip(request)}",
                settings.rate_limit_download_ip,
                settings.rate_limit_download_ip_window_seconds,
            )
        ]
    _apply_buckets(request, buckets)


def limit_change_password(
    request: Request,
    user: User = Depends(get_current_user),
) -> None:
    """PATCH /api/account/password — per-user."""
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "change_password_user",
            f"u:{user.id}",
            settings.rate_limit_change_password_user,
            settings.rate_limit_change_password_user_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


# P1-11's new limiters reuse existing config fields (config.py is not
# part of this change): the generous per-user read ceiling is
# ``rate_limit_download_user`` (120/hour) and the per-IP ceiling is
# ``rate_limit_download_ip`` (60/hour). If config.py later gains
# dedicated fields, point the helpers at them.


def _limit_per_user(
    request: Request, user: User, scope: str, limit: int, window: int
) -> None:
    """One per-user bucket for a read/auth endpoint (P1-11)."""
    if not settings.rate_limit_enabled:
        return
    buckets = [_check_once(scope, f"u:{user.id}", limit, window)]
    _apply_buckets(request, buckets)


def _limit_per_ip(request: Request, scope: str, limit: int, window: int) -> None:
    """One per-IP bucket (P1-11)."""
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(scope, f"ip:{get_client_ip(request)}", limit, window)
    ]
    _apply_buckets(request, buckets)


def limit_me(request: Request, user: User = Depends(get_current_user)) -> None:
    """GET /api/auth/me — per-user, generous (120/hour)."""
    _limit_per_user(
        request, user, "me_user",
        settings.rate_limit_download_user,
        settings.rate_limit_download_user_window_seconds,
    )


def limit_logout(request: Request) -> None:
    """POST /api/auth/logout — per-IP, generous (60/hour)."""
    _limit_per_ip(
        request, "logout_ip",
        settings.rate_limit_download_ip,
        settings.rate_limit_download_ip_window_seconds,
    )


def limit_logout_all(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    """POST /api/auth/logout-all — per-user, generous (120/hour)."""
    _limit_per_user(
        request, user, "logout_all_user",
        settings.rate_limit_download_user,
        settings.rate_limit_download_user_window_seconds,
    )


async def limit_resend_verification(request: Request) -> None:
    """POST /api/auth/resend-verification — per-IP AND per-email buckets.

    Reuses the forgot-password email bucket pattern (same generous
    numbers): an attacker must not be able to spam one address with
    verification mail, and a shared IP must not be able to spray
    resends across addresses.
    """
    if not settings.rate_limit_enabled:
        return
    ip = get_client_ip(request)
    buckets = [
        _check_once(
            "resend_ip",
            f"ip:{ip}",
            settings.rate_limit_forgot_ip,
            settings.rate_limit_forgot_ip_window_seconds,
        )
    ]
    email = await _email_from_body(request)
    if email is not None:
        buckets.append(
            _check_once(
                "resend_email",
                f"email:{_email_key(email)}",
                settings.rate_limit_forgot_email,
                settings.rate_limit_forgot_email_window_seconds,
            )
        )
    _apply_buckets(request, buckets)


def limit_dashboard_overview(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    """GET /api/dashboard/overview — per-user, generous (120/hour)."""
    _limit_per_user(
        request, user, "dashboard_overview_user",
        settings.rate_limit_download_user,
        settings.rate_limit_download_user_window_seconds,
    )


def limit_dashboard_history(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    """GET /api/dashboard/history — per-user, generous (120/hour)."""
    _limit_per_user(
        request, user, "dashboard_history_user",
        settings.rate_limit_download_user,
        settings.rate_limit_download_user_window_seconds,
    )


def limit_account_me(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    """GET /api/account/me — per-user, generous (120/hour)."""
    _limit_per_user(
        request, user, "account_me_user",
        settings.rate_limit_download_user,
        settings.rate_limit_download_user_window_seconds,
    )


def limit_delete_account(
    request: Request, user: User = Depends(get_current_user)
) -> None:
    """DELETE /api/account — per-user.

    Reuses the change-password limiter's numbers (10/hour per user):
    account deletion is a destructive, password-gated action and gets
    the same abuse ceiling as a password change (P0-4).
    """
    if not settings.rate_limit_enabled:
        return
    buckets = [
        _check_once(
            "delete_account_user",
            f"u:{user.id}",
            settings.rate_limit_change_password_user,
            settings.rate_limit_change_password_user_window_seconds,
        )
    ]
    _apply_buckets(request, buckets)


# Re-exported for tests that want to drive the limiter directly.
__all__ = [
    "close_client",
    "get_client",
    "get_client_ip",
    "RateLimitHeadersMiddleware",
    "limit_account_me",
    "limit_change_password",
    "limit_dashboard_history",
    "limit_dashboard_overview",
    "limit_delete_account",
    "limit_download",
    "limit_forgot_password",
    "limit_login",
    "limit_logout",
    "limit_logout_all",
    "limit_me",
    "limit_refresh",
    "limit_register",
    "limit_resend_verification",
    "limit_reset_password",
    "limit_upload",
    "limit_verify_email",
    "set_client",
]
