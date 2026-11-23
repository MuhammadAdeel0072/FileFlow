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
