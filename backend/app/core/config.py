"""FileFlow backend settings (pydantic-settings).

Every secret / deployment-specific value comes from the environment (or a
``.env`` file in local dev). No secret is ever hardcoded here.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"
    log_level: str = "INFO"

    cors_origins: list[str] = ["http://localhost:3000"]

    database_url: str = (
        "postgresql+psycopg://fileflow:change-me-in-production@localhost:5432/fileflow"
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


settings = Settings()
