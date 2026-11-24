"""Stage 2 initial schema: conversion_jobs, uploaded_files, converted_files.

Revision ID: 0001_stage2_jobs
Revises: (none — first migration)
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_stage2_jobs"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversion_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=True),
        sa.Column("conversion_name", sa.String(64), nullable=False),
        sa.Column("input_format", sa.String(16), nullable=False),
        sa.Column("output_format", sa.String(16), nullable=False),
        sa.Column("options_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), nullable=False, server_default="uploaded"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("original_filename", sa.String(255), nullable=True),
        sa.Column("output_filename", sa.String(255), nullable=True),
        sa.Column("output_size_bytes", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
    )
    op.create_table(
        "uploaded_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("stored_filename", sa.String(255), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["conversion_jobs.id"], ondelete="CASCADE"),
    )
    op.create_table(
        "converted_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("stored_filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["conversion_jobs.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_conversion_jobs_user_created", "conversion_jobs", ["user_id", "created_at"])
    op.create_index("ix_uploaded_files_expires", "uploaded_files", ["expires_at"])
    op.create_index("ix_converted_files_expires", "converted_files", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_converted_files_expires", table_name="converted_files")
    op.drop_index("ix_uploaded_files_expires", table_name="uploaded_files")
    op.drop_index("ix_conversion_jobs_user_created", table_name="conversion_jobs")
    op.drop_table("converted_files")
    op.drop_table("uploaded_files")
    op.drop_table("conversion_jobs")
