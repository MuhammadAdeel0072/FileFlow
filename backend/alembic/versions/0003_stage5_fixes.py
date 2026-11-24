"""Stage 5 fixes: merge order + stale-job reaper start time.

Revision ID: 0003_stage5_fixes
Revises: 0002_stage3_auth

- ``uploaded_files.sort_order`` (INTEGER NOT NULL DEFAULT 0): the
  upload order of a job's files. ``created_at`` alone cannot order a
  merge — ties / clock granularity can reorder inputs — so the worker
  sorts by ``(sort_order, created_at)``.
- ``conversion_jobs.started_at`` (DateTime, nullable): set by the
  worker when its atomic claim succeeds. The stale-job reaper keys
  on this, not ``created_at`` — a job queued >30 min under backlog
  must not be reaped mid-conversion, and a job that never started
  stays queued (it is not reaped at all).

Both changes are plain ``op.add_column`` — they work identically on
PostgreSQL and SQLite, no table rebuild, no data copied or dropped.
Existing rows get ``sort_order = 0`` and ``started_at = NULL`` from
the server default / nullability.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_stage5_fixes"
down_revision = "0002_stage3_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "uploaded_files",
        sa.Column(
            "sort_order", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "conversion_jobs",
        sa.Column("started_at", sa.DateTime(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("conversion_jobs", "started_at")
    op.drop_column("uploaded_files", "sort_order")
