"""Settings / infra-config tests (Stage 4 infra repair).

Covers the config guards added with the Docker/Compose/Redis repair:
CORS_ORIGINS parsing (bare string, comma-separated, JSON list, "*" is
rejected), the Celery queue declarations, the JWT-algorithm check, and
the production fail-fast guards (placeholder/short JWT secret,
placeholder DB password, rate limiter off, eager Celery on).

Note: conftest sets test env vars (a throwaway SQLite DATABASE_URL, a
fixed test JWT secret, CELERY_TASK_ALWAYS_EAGER=true) before import.
Tests that need production behaviour therefore pass explicit kwargs —
init kwargs take priority over env vars in pydantic-settings.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.workers.celery_app import celery_app

_VALID_PROD_SECRET = "k" * 64
_VALID_PROD_DB = "postgresql+psycopg://fileflow:real-password-here@db:5432/fileflow"


def _prod_settings(**overrides) -> Settings:
    """A valid production Settings; overrides break one guard at a time."""
    kwargs = {
        "environment": "production",
        "jwt_secret_key": _VALID_PROD_SECRET,
        "database_url": _VALID_PROD_DB,
        "celery_task_always_eager": False,
        "rate_limit_enabled": True,
    }
    kwargs.update(overrides)
    return Settings(**kwargs)


# ---------------------------------------------------------------------------
# CORS_ORIGINS parsing (P0-2)
# ---------------------------------------------------------------------------


def test_cors_origins_bare_string_via_env(monkeypatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    assert Settings().cors_origins == ["http://localhost:3000"]


def test_cors_origins_comma_separated_via_env(monkeypatch) -> None:
    monkeypatch.setenv(
        "CORS_ORIGINS", "http://localhost:3000, http://localhost:3001 "
    )
    assert Settings().cors_origins == [
        "http://localhost:3000",
        "http://localhost:3001",
    ]


def test_cors_origins_json_list_via_env(monkeypatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", '["http://localhost:3000"]')
    assert Settings().cors_origins == ["http://localhost:3000"]


def test_cors_origins_list_kwarg() -> None:
    assert Settings(cors_origins=["http://a.test", "http://b.test"]).cors_origins == [
        "http://a.test",
        "http://b.test",
    ]


def test_cors_origins_bare_string_kwarg() -> None:
    assert Settings(cors_origins="http://localhost:3000").cors_origins == [
        "http://localhost:3000"
    ]


def test_cors_origins_wildcard_rejected() -> None:
    # Credentials are allowed (allow_credentials=True), so "*" must fail.
    with pytest.raises(ValidationError, match=r"must not contain '\*'"):
        Settings(cors_origins=["*"])
    with pytest.raises(ValidationError, match=r"must not contain '\*'"):
        Settings(cors_origins="*")
    with pytest.raises(ValidationError, match=r"must not contain '\*'"):
        Settings(cors_origins='["http://localhost:3000", "*"]')


def test_cors_origins_empty_string_is_empty_list(monkeypatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "")
    assert Settings().cors_origins == []


# ---------------------------------------------------------------------------
# Celery queue routing (P0-1)
# ---------------------------------------------------------------------------


def test_celery_declares_default_and_priority_queues() -> None:
    queue_names = {queue.name for queue in celery_app.conf.task_queues}
    assert queue_names == {"default", "priority"}


def test_celery_default_queue_is_default() -> None:
    assert celery_app.conf.task_default_queue == "default"


# ---------------------------------------------------------------------------
# JWT algorithm (config guard)
# ---------------------------------------------------------------------------


def test_jwt_algorithm_must_be_hs256() -> None:
    with pytest.raises(ValidationError, match="HS256"):
        Settings(jwt_algorithm="none")
    with pytest.raises(ValidationError, match="HS256"):
        Settings(jwt_algorithm="RS256")
    assert Settings(jwt_algorithm="HS256").jwt_algorithm == "HS256"


# ---------------------------------------------------------------------------
# Production fail-fast guards (P1-3 + config guards)
# ---------------------------------------------------------------------------


def test_production_valid_settings_pass() -> None:
    settings = _prod_settings()
    assert settings.environment == "production"


def test_production_rejects_placeholder_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        _prod_settings(
            jwt_secret_key="change-me-generate-a-random-64-char-secret"
        )


def test_production_rejects_short_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        _prod_settings(jwt_secret_key="short")


def test_production_rejects_placeholder_db_password() -> None:
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        _prod_settings(
            database_url="postgresql+psycopg://fileflow:change-me-in-production@db:5432/fileflow"
        )


def test_production_rejects_rate_limit_disabled() -> None:
    with pytest.raises(ValidationError, match="RATE_LIMIT_ENABLED"):
        _prod_settings(rate_limit_enabled=False)


def test_production_rejects_eager_celery() -> None:
    with pytest.raises(ValidationError, match="CELERY_TASK_ALWAYS_EAGER"):
        _prod_settings(celery_task_always_eager=True)


def test_non_production_allows_dev_placeholders() -> None:
    # The guards fire for production only: local dev / tests keep the
    # documented placeholders and eager mode.
    settings = Settings(
        environment="development",
        jwt_secret_key="change-me-generate-a-random-64-char-secret",
        database_url="postgresql+psycopg://fileflow:change-me-in-production@localhost:5432/fileflow",
        celery_task_always_eager=True,
        rate_limit_enabled=False,
    )
    assert settings.environment == "development"
