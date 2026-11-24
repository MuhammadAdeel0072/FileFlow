"""FileFlow API — FastAPI application entrypoint.

Stage 2: health + uploads/jobs/conversions + signed downloads.
Routers for auth, billing and dashboard land in later stages.
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth, dashboard, downloads, uploads
from app.conversions import register_all  # noqa: F401  (registers converters)
from app.core.config import settings
from app.core.logging import configure_logging
from app.core.rate_limit import (
    RateLimitHeadersMiddleware,
    close_client,
    get_client as get_rate_limit_client,
)
from app.db import init_db

logger = configure_logging(settings.log_level)


class SecurityHeadersMiddleware:
    """Pure-ASGI middleware: security headers on every response (P1-7).

    HSTS is set always — browsers simply ignore it over plain http,
    so there is no need (and no safe signal) to condition it on the
    environment, and the API must be HSTS-protected wherever it is
    served over TLS. No CSP that could break the Next.js app: the API
    serves JSON only, so a restrictive ``default-src 'none'`` CSP plus
    ``frame-ancestors 'none'`` is safe here. Frontend page headers are
    the frontend's job (next.config.mjs). Pure ASGI (like
    RateLimitHeadersMiddleware) so downloads stream untouched.
    """

    _HEADERS = {
        "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
        "X-Frame-Options": "DENY",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    }

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.decode("latin-1").lower()
                    not in {h.lower() for h in self._HEADERS}
                ]
                headers += [
                    (k.encode("latin-1"), v.encode("latin-1"))
                    for k, v in self._HEADERS.items()
                ]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info("fileflow backend starting (environment=%s)", settings.environment)
    init_db()
    # Create the rate-limiter Redis client (lazy connect — a dead Redis
    # does not fail startup; the first command fails instead and the
    # limiter turns that into a 503, fail closed). If a client was
    # already injected (tests), it is kept.
    get_rate_limit_client()
    yield
    close_client()
    logger.info("fileflow backend shutting down")


app = FastAPI(
    title="FileFlow API",
    description="Online document and file conversion platform.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Copies the X-RateLimit-* headers the limiter records on the request
# state onto the final response (success and error alike). Pure ASGI,
# so FileResponse downloads stream untouched.
app.add_middleware(RateLimitHeadersMiddleware)

# Security headers on every response (P1-7).
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(uploads.router)
app.include_router(downloads.router)
app.include_router(auth.router)
app.include_router(dashboard.router)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    """Liveness probe used by Docker healthchecks and load balancers."""
    return {"status": "ok"}


@app.get("/api/health", tags=["health"])
def api_health() -> dict[str, str]:
    """Namespaced health endpoint for API clients / monitoring."""
    return {"status": "ok"}
