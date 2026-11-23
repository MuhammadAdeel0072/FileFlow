"""FileFlow SQLAlchemy models (Stage 2).

Three tables, per docs/ARCHITECTURE.md (users/subscriptions/quota tables
land in Stage 3 with auth):

- ``ConversionJob`` — one conversion request; status drives the API and UI.
- ``UploadedFile`` — one stored input file per job (merge jobs have >1).
- ``ConvertedFile`` — the single stored output file per job (split jobs
  produce one ZIP output file, so one row still suffices).

IDs are UUID strings; foreign keys cascade on job delete so removing a job
removes its file records (the files on disk are removed by the cleanup
sweep). ``expires_at`` drives retention: guest jobs expire after
``guest_retention_hours``, logged-in jobs after ``authed_retention_days``
(Stage 2 jobs are all guest jobs until auth lands in Stage 3).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def _utcnow() -> datetime:
    # Naive UTC: the DateTime columns store no tzinfo (SQLite and the
    # Postgres schema both), so every comparison must also be naive.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _new_uuid() -> str:
    return str(uuid.uuid4())


class ConversionJob(Base):
    """One conversion request from upload to download."""

    __tablename__ = "conversion_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    # Nullable until Stage 3 auth: guest jobs have no user.
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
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
