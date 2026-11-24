"""FileFlow backend settings (pydantic-settings).

Every secret / deployment-specific value comes from the environment (or a
``.env`` file in local dev). No secret is ever hardcoded here.
"""

import json
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Placeholder values that must never reach production. The production
# guards in ``_enforce_production_guards`` reject them at startup.
_DEFAULT_JWT_SECRET = "change-me-generate-a-random-64-char-secret"
_DEFAULT_DB_PASSWORD_MARKER = "change-me"


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"

    # CORS_ORIGINS accepts three shapes (see _parse_cors_origins):
    #   * a bare string:            CORS_ORIGINS=http://localhost:3000
    #   * a comma-separated string: CORS_ORIGINS=http://localhost:3000,http://localhost:3001
    #   * a JSON list:              CORS_ORIGINS='["http://localhost:3000"]'
    # ``NoDecode`` is required: without it pydantic-settings tries to
    # json.loads() the raw env string first and raises SettingsError on
    # a bare string before any validator runs (that crash is what took
    # the backend down in Compose). With NoDecode the raw string reaches
    # the validator below, which does the parsing.
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value):
        """Parse CORS_ORIGINS from a list, a JSON list, or a plain /
        comma-separated string. Rejects ``"*"``: the app serves CORS
        with ``allow_credentials=True`` (see main.py), so a wildcard
        origin would be rejected by browsers and is a security risk —
        list explicit origins instead."""
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return []
            parsed = None
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            items = parsed if isinstance(parsed, list) else text.split(",")
        elif isinstance(value, (list, tuple)):
            items = list(value)
        else:
            raise ValueError(
                "CORS_ORIGINS must be a list, a JSON list string, or a "
                "comma-separated string"
            )
        origins = [str(item).strip() for item in items if str(item).strip()]
        if "*" in origins:
            raise ValueError(
                "CORS_ORIGINS must not contain '*' — credentials are "
                "allowed (allow_credentials=True), so list explicit "
                "origins instead"
            )
        return origins

    @model_validator(mode="after")
    def _enforce_production_guards(self):
        """Fail fast on unsafe configuration.

        The algorithm check applies in every environment (``"none"``
        must never be accepted). The remaining guards fire only when
        ``environment == "production"`` so tests and local dev — which
        run with the documented dev placeholders — are unaffected.
        """
        if self.jwt_algorithm != "HS256":
            raise ValueError(
                f"JWT_ALGORITHM must be exactly 'HS256' (got "
                f"{self.jwt_algorithm!r}); 'none' and other algorithms "
                "are not allowed"
            )
        if self.environment == "production":
            if (
                self.jwt_secret_key == _DEFAULT_JWT_SECRET
                or len(self.jwt_secret_key) < 32
            ):
                raise ValueError(
                    "production requires JWT_SECRET_KEY to be a real "
                    "secret of at least 32 characters (generate one with "
                    "secrets.token_urlsafe(64)); the default placeholder "
                    "is not allowed"
                )
            if _DEFAULT_DB_PASSWORD_MARKER in self.database_url:
                raise ValueError(
                    "production requires DATABASE_URL with a real "
                    "password; the default placeholder 'change-me' is "
                    "still present"
                )
            if not self.rate_limit_enabled:
                raise ValueError(
                    "RATE_LIMIT_ENABLED=false is not allowed in production"
                )
            if self.celery_task_always_eager:
                raise ValueError(
                    "CELERY_TASK_ALWAYS_EAGER=true is not allowed in "
                    "production"
                )
        return self

    database_url: str = Field(
        default="postgresql+psycopg://fileflow:change-me-in-production@localhost:5432/fileflow"
    )
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"

    jwt_secret_key: str = "change-me-generate-a-random-64-char-secret"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    storage_path: str = "/data/storage"
    max_file_size_free_mb: int = 25
    max_file_size_pro_mb: int = 100
    guest_retention_hours: int = 24
    authed_retention_days: int = 7
    download_link_ttl_minutes: int = 60
    # Tests / local eager execution: when True, Celery tasks run in-process
    # (task_always_eager). Live deployments must leave this False; the
    # worker then consumes from Redis. Never enabled in production.
    celery_task_always_eager: bool = False

    # Email (Stage 3 auth). No real secrets anywhere: defaults are empty /
    # local-only. When mail_smtp_host is empty, development logs the link
    # (DevLogMailer) and production refuses to send (see services.mailer).
    frontend_url: str = "http://localhost:3000"
    mail_smtp_host: str = ""
    mail_smtp_port: int = 587
    mail_smtp_user: str = ""
    mail_smtp_password: str = ""
    mail_from: str = "noreply@fileflow.local"
    email_token_ttl_hours: int = 24
    password_reset_token_ttl_minutes: int = 60

    # Conversion limits (Stage 4 Phase 3). All env-overridable with safe
    # defaults; pydantic rejects invalid values at startup so a bad
    # deployment fails loudly instead of running with no limits.
    # libreoffice_binary is the soffice executable used for Word /
    # PowerPoint -> PDF (overridable for tests / local dev).
    libreoffice_binary: str = "soffice"
    # Per-conversion subprocess timeout, in seconds. Must stay below the
    # Celery soft time limit (240 s) so a timeout is recorded as a clean
    # job failure instead of a killed worker.
    libreoffice_timeout_seconds: int = Field(default=180, ge=1)
    pdf_to_word_max_pages: int = Field(default=200, ge=1)
    pdf_to_excel_max_pages: int = Field(default=200, ge=1)
    pdf_to_images_max_pages: int = Field(default=100, ge=1)
    pdf_to_images_default_dpi: int = Field(default=150, ge=72, le=300)
    # Largest converted output a job may produce, in MB. Enforced in the
    # worker after conversion; an over-cap output is deleted and the job
    # fails with a clear message instead of filling storage.
    max_output_size_mb: int = Field(default=100, ge=1)

    # Rate limiting (Stage 4 Phase 1). Every limit is env-overridable
    # (e.g. RATE_LIMIT_LOGIN_IP=10). Limits are read at request time,
    # so tests may override them with monkeypatch and ops with env vars.
    # rate_limit_enabled exists for tests/ops ONLY — it must NEVER be
    # False in production: disabling the limiter removes the abuse
    # protection the rest of the system assumes is present.
    rate_limit_enabled: bool = True
    # Trusted reverse proxies (CIDRs). Default: EMPTY — forwarded
    # headers are never trusted until a properly configured reverse
    # proxy exists (Anti's decision, 2026-11-23). The limiter then uses
    # the direct peer IP only.
    trusted_proxies: list[str] = []
    rate_limit_redis_prefix: str = "ff:rl:"
    rate_limit_login_ip: int = 10
    rate_limit_login_ip_window_seconds: int = 900
    rate_limit_login_email: int = 5
    rate_limit_login_email_window_seconds: int = 900
    rate_limit_register_ip: int = 5
    rate_limit_register_ip_window_seconds: int = 3600
    rate_limit_refresh_ip: int = 60
    rate_limit_refresh_ip_window_seconds: int = 3600
    rate_limit_forgot_ip: int = 10
    rate_limit_forgot_ip_window_seconds: int = 3600
    rate_limit_forgot_email: int = 5
    rate_limit_forgot_email_window_seconds: int = 3600
    rate_limit_reset_ip: int = 10
    rate_limit_reset_ip_window_seconds: int = 3600
    rate_limit_verify_ip: int = 10
    rate_limit_verify_ip_window_seconds: int = 3600
    rate_limit_upload_user: int = 30
    rate_limit_upload_user_window_seconds: int = 3600
    rate_limit_upload_guest: int = 10
    rate_limit_upload_guest_window_seconds: int = 3600
    rate_limit_upload_ip: int = 60
    rate_limit_upload_ip_window_seconds: int = 3600
    rate_limit_download_user: int = 120
    rate_limit_download_user_window_seconds: int = 3600
    rate_limit_download_ip: int = 60
    rate_limit_download_ip_window_seconds: int = 3600
    rate_limit_change_password_user: int = 10
    rate_limit_change_password_user_window_seconds: int = 3600

    # Payments (Stripe placeholder — NO live processing). Empty until a
    # verified Stripe workflow is configured. Declared here so the
    # STRIPE_* values Compose passes are actually read (previously they
    # were silently ignored: extra="ignore" dropped them).
    stripe_secret_key: str = ""
    stripe_publishable_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_pro_price_id: str = ""


settings = Settings()
