"""FileFlow database layer (Stage 2).

SQLAlchemy 2.0 engine/session factory plus the declarative ``Base``.
The engine is built from ``settings.database_url`` at import time, so
tests must set ``DATABASE_URL`` *before* importing this module (see
``tests/conftest.py``). Models stay Postgres-compatible: UUIDs are stored
as strings (``String(36)``) rather than a Postgres-only UUID type, and
timestamps are naive UTC datetimes — the same code runs on Postgres in
Docker Compose and on SQLite in tests.
"""

from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    """Declarative base for all FileFlow models."""


def _make_engine():
    url = settings.database_url
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    return create_engine(url, connect_args=connect_args, pool_pre_ping=True)


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def init_db() -> None:
    """Create all tables (dev/test bootstrap).

    Production schema changes go through Alembic migrations
    (``backend/alembic/``); this is only the bootstrap that lets a fresh
    database — or the SQLite test database — start serving.
    """
    # Import models so their tables are registered on Base.metadata.
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    # Seed the plan catalogue (idempotent upsert of free/pro). Imported
    # lazily to avoid a cycle: services.auth imports app.models.
    from app.services.auth import seed_plans

    session = SessionLocal()
    try:
        seed_plans(session)
        session.commit()
    finally:
        session.close()


def get_session():
    """Yield a DB session; FastAPI dependency (closes it afterwards)."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
