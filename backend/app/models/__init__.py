"""FileFlow SQLAlchemy models (Stage 3 — auth added).

Stage 2 tables (ConversionJob / UploadedFile / ConvertedFile) are unchanged
in behaviour; Stage 3 adds:

- ``User`` — account, argon2 password hash, soft-delete via ``deleted_at``.
- ``Session`` — one row per issued refresh token (hashed, revocable).
- ``Plan`` — plan catalogue (``free`` / ``pro``), seeded by ``seed_plans``.
- ``Subscription`` — a user's current plan + billing period.
- ``UsageRecord`` — conversions used in a calendar-month period, keyed by
  either a ``user_id`` or a ``guest_id`` (exactly one of the two is set).
- ``AuthToken`` — single-use email-verification / password-reset tokens;
  only the SHA-256 hash of the raw token is stored.

IDs are UUID strings; timestamps are naive UTC datetimes everywhere
(the DateTime columns store no tzinfo, so every comparison is naive too).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _utcnow() -> datetime:
    # Naive UTC: the DateTime columns store no tzinfo (SQLite and the
    # Postgres schema both), so every comparison must also be naive.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    """One FileFlow account."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow
    )
    # Soft-delete: a set value means the account is deleted; login and
    # Bearer auth reject soft-deleted users.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    sessions: Mapped[list["Session"]] = relationship(
        "Session", back_populates="user", cascade="all, delete-orphan"
    )
    subscriptions: Mapped[list["Subscription"]] = relationship(
        "Subscription", back_populates="user", cascade="all, delete-orphan"
    )
    auth_tokens: Mapped[list["AuthToken"]] = relationship(
        "AuthToken", back_populates="user", cascade="all, delete-orphan"
    )
    usage_records: Mapped[list["UsageRecord"]] = relationship(
        "UsageRecord", back_populates="user", cascade="all, delete-orphan"
    )
    jobs: Mapped[list["ConversionJob"]] = relationship(
        "ConversionJob", back_populates="user"
    )


class Session(Base):
    """One issued refresh token (stored only as a SHA-256 hash).

    A row is created at login, revoked (``revoked_at`` set) on rotation or
    logout, and expires at ``expires_at``. The raw refresh token is an
    opaque random string handed to the client as an HttpOnly cookie; it is
    never stored.
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    refresh_token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship("User", back_populates="sessions")


class Plan(Base):
    """A subscription plan (catalogue row, seeded — not user-editable)."""

    __tablename__ = "plans"

    # Slug primary key, e.g. "free" / "pro".
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    # Monthly conversion limit. 0 is the unlimited sentinel (pro): no
    # numeric cap, subject to fair use — see services.auth.seed_plans.
    monthly_conversion_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    max_file_size_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_queue: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # How many days of job history the plan keeps.
    history_days: Mapped[int] = mapped_column(Integer, nullable=False)

    subscriptions: Mapped[list["Subscription"]] = relationship(
        "Subscription", back_populates="plan"
    )


class Subscription(Base):
    """A user's plan for one billing period (calendar month for free)."""

    __tablename__ = "subscriptions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("plans.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    # active | cancelled | past_due | trialing — Stripe statuses land here
    # in the billing stage; Stage 3 only ever writes "active".
    current_period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    stripe_customer_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    stripe_subscription_id: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    user: Mapped[User] = relationship("User", back_populates="subscriptions")
    plan: Mapped[Plan] = relationship("Plan", back_populates="subscriptions")


class UsageRecord(Base):
    """Conversions used in one calendar-month period.

    Exactly one of ``user_id`` / ``guest_id`` is set (enforced by a CHECK
    constraint). One row per owner per period (unique on each key + period
    start); the quota check in a later stage increments
    ``conversions_used`` against the owner's current plan.
    """

    __tablename__ = "usage_records"
    __table_args__ = (
        UniqueConstraint("user_id", "period_start", name="uq_usage_user_period"),
        UniqueConstraint("guest_id", "period_start", name="uq_usage_guest_period"),
        CheckConstraint(
            "(user_id IS NOT NULL AND guest_id IS NULL)"
            " OR (user_id IS NULL AND guest_id IS NOT NULL)",
            name="ck_usage_exactly_one_owner",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    guest_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    period_start: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    conversions_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    user: Mapped[User | None] = relationship("User", back_populates="usage_records")


class AuthToken(Base):
    """Single-use email-verification / password-reset token.

    Only the SHA-256 hash of the raw token is stored; the raw token is
    delivered to the user once (by email, or dev-logged in development)
    and can never be recovered from this row. ``used_at`` makes reuse
    detectable and rejectable.
    """

    __tablename__ = "auth_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # "verify_email" | "reset_password"
    purpose: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    user: Mapped[User] = relationship("User", back_populates="auth_tokens")


class ConversionJob(Base):
    """One conversion request from upload to download."""

    __tablename__ = "conversion_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    # Nullable: guest jobs have no user.
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Guest owner id (UUID string issued to anonymous clients); exactly
    # one of user_id / guest_id identifies the owner of a job.
    guest_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # Queue priority: "standard" (free) or "priority" (pro). The worker
    # stage reads this; Stage 3 only stores it.
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="standard"
    )
    conversion_name: Mapped[str] = mapped_column(String(64), nullable=False)
    input_format: Mapped[str] = mapped_column(String(16), nullable=False)
    output_format: Mapped[str] = mapped_column(String(16), nullable=False)
    # Validated conversion options as JSON (rotation degrees, page range,
    # resize dimensions, quality...). Only whitelisted keys are stored.
    options_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="uploaded")
    # uploaded | queued | processing | completed | failed | cancelled
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    output_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    output_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Set by the worker when its atomic claim succeeds (Stage 5, P1-6):
    # the stale-job reaper keys on this, never on created_at, so a job
    # queued >30 min under backlog is not reaped mid-conversion.
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User | None] = relationship("User", back_populates="jobs")
    inputs: Mapped[list["UploadedFile"]] = relationship(
        "UploadedFile", back_populates="job", cascade="all, delete-orphan"
    )
    outputs: Mapped[list["ConvertedFile"]] = relationship(
        "ConvertedFile", back_populates="job", cascade="all, delete-orphan"
    )


class UploadedFile(Base):
    """One stored input file belonging to a job."""

    __tablename__ = "uploaded_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversion_jobs.id", ondelete="CASCADE"), nullable=False
    )
    # Randomised storage name (UUID + extension) — never the user filename.
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Upload order within the job (Stage 5, P1-5): 0, 1, 2, ... in the
    # order the files were received. The worker sorts merges by
    # (sort_order, created_at) — created_at alone can tie.
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    job: Mapped[ConversionJob] = relationship("ConversionJob", back_populates="inputs")


class ConvertedFile(Base):
    """The stored output file produced by a completed job."""

    __tablename__ = "converted_files"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversion_jobs.id", ondelete="CASCADE"), nullable=False
    )
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow
    )

    job: Mapped[ConversionJob] = relationship("ConversionJob", back_populates="outputs")
