"""FileFlow API — FastAPI application entrypoint (Stage 1 foundation).

Only the health endpoints exist so far. Routers for auth, uploads, jobs and
downloads land in later stages.
"""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging import configure_logging

logger = configure_logging(settings.log_level)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info("fileflow backend starting (environment=%s)", settings.environment)
    yield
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


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    """Liveness probe used by Docker healthchecks and load balancers."""
    return {"status": "ok"}


@app.get("/api/health", tags=["health"])
def api_health() -> dict[str, str]:
    """Namespaced health endpoint for API clients / monitoring."""
    return {"status": "ok"}
