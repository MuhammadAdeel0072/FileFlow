"""Stage 3 auth schema: users, sessions, plans, subscriptions,
usage_records, auth_tokens; conversion_jobs gains guest_id, priority,
and a FK from user_id to users.id.

Revision ID: 0002_stage3_auth
Revises: 0001_stage2_jobs

Dialect note (fixed 2026-11-24): the conversion_jobs changes MUST NOT
use ``batch_alter_table(..., recreate="always")`` on PostgreSQL.
Rebuilding the table drops its primary key, and the
``uploaded_files`` / ``converted_files`` foreign keys depend on that
key — Postgres refuses with ``DependentObjectsStillExist`` (and the
``DROP ... CASCADE`` hint would destroy those FKs). So PostgreSQL
uses plain ``ALTER TABLE`` (add columns + add FK, primary key and
dependent FKs untouched), while SQLite — which cannot add or drop a
FK with plain ALTER TABLE — keeps the batch rebuild. The batch path
is SQLite-only; it never runs against PostgreSQL.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context as alembic_context
from alembic import op

revision = "0002_stage3_auth"
down_revision = "0001_stage2_jobs"
branch_labels = None
depends_on = None


def _is_sqlite() -> bool:
    """True when the migration runs against SQLite.

    Online mode has a live bind; offline mode (``--sql`` emission)
    has none, so fall back to the configured dialect.
    """
    bind = op.get_bind()
    if bind is not None:
        return bind.dialect.name == "sqlite"
    ctx = alembic_context.get_context()
    return ctx.dialect is not None and ctx.dialect.name == "sqlite"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_table(
        "sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("refresh_token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("refresh_token_hash", name="uq_sessions_refresh_token_hash"),
    )
    op.create_index(
        "ix_sessions_refresh_token_hash", "sessions", ["refresh_token_hash"], unique=True
    )
    op.create_table(
        "plans",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("monthly_conversion_limit", sa.Integer(), nullable=False),
        sa.Column("max_file_size_mb", sa.Integer(), nullable=False),
        sa.Column("priority_queue", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("history_days", sa.Integer(), nullable=False),
    )
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("plan_id", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("current_period_start", sa.DateTime(), nullable=False),
        sa.Column("current_period_end", sa.DateTime(), nullable=False),
        sa.Column("stripe_customer_id", sa.String(255), nullable=True),
        sa.Column("stripe_subscription_id", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.id"]),
    )
    op.create_table(
        "usage_records",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=True),
        sa.Column("guest_id", sa.String(36), nullable=True),
        sa.Column("period_start", sa.DateTime(), nullable=False),
        sa.Column("period_end", sa.DateTime(), nullable=False),
        sa.Column("conversions_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "(user_id IS NOT NULL AND guest_id IS NULL)"
            " OR (user_id IS NULL AND guest_id IS NOT NULL)",
            name="ck_usage_exactly_one_owner",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint(
            "user_id", "period_start", name="uq_usage_user_period"
        ),
        sa.UniqueConstraint(
            "guest_id", "period_start", name="uq_usage_guest_period"
        ),
    )
    op.create_table(
        "auth_tokens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("token_hash", name="uq_auth_tokens_token_hash"),
    )
    op.create_index("ix_auth_tokens_token_hash", "auth_tokens", ["token_hash"], unique=True)
    # conversion_jobs: guest owner id, queue priority, FK to users.
    # PostgreSQL: plain ALTER TABLE — the primary key and the
    # uploaded_files / converted_files FKs that reference it are
    # untouched. SQLite: batch rebuild (plain ALTER TABLE cannot add
    # or drop a FK there). Adding the NOT NULL `priority` column with
    # a server default fills existing rows with "standard"; adding
    # the FK validates existing user_id values (NULLs pass; Stage 2
    # never wrote a user_id, so a populated table upgrades cleanly).
    if _is_sqlite():
        with op.batch_alter_table("conversion_jobs", recreate="always") as batch:
            batch.add_column(sa.Column("guest_id", sa.String(36), nullable=True))
            batch.add_column(
                sa.Column(
                    "priority", sa.String(16), nullable=False, server_default="standard"
                )
            )
            batch.create_foreign_key(
                "fk_conversion_jobs_user_id",
                "users",
                ["user_id"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        op.add_column(
            "conversion_jobs", sa.Column("guest_id", sa.String(36), nullable=True)
        )
        op.add_column(
            "conversion_jobs",
            sa.Column(
                "priority", sa.String(16), nullable=False, server_default="standard"
            ),
        )
        op.create_foreign_key(
            "fk_conversion_jobs_user_id",
            "conversion_jobs",
            "users",
            ["user_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    # Reverse of upgrade(): drop the FK first, then the two columns.
    # PostgreSQL uses plain ALTER TABLE (no table rebuild, no CASCADE);
    # SQLite needs the batch rebuild to drop a FK.
    if _is_sqlite():
        with op.batch_alter_table("conversion_jobs", recreate="always") as batch:
            batch.drop_constraint("fk_conversion_jobs_user_id", type_="foreignkey")
            batch.drop_column("priority")
            batch.drop_column("guest_id")
    else:
        op.drop_constraint(
            "fk_conversion_jobs_user_id", "conversion_jobs", type_="foreignkey"
        )
        op.drop_column("conversion_jobs", "priority")
        op.drop_column("conversion_jobs", "guest_id")
    op.drop_index("ix_auth_tokens_token_hash", table_name="auth_tokens")
    op.drop_table("auth_tokens")
    op.drop_table("usage_records")
    op.drop_table("subscriptions")
    op.drop_table("plans")
    op.drop_index("ix_sessions_refresh_token_hash", table_name="sessions")
    op.drop_table("sessions")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
