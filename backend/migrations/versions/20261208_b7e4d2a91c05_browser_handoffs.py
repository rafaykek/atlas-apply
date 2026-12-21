"""browser_handoffs, browser_handoff_events, api_tokens: human hand-off for portal checks + extension tokens

Revision ID: b7e4d2a91c05
Revises: a3c9e1f2b7d4
Create Date: 2026-12-08 09:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

import app.models.tables

revision: str = "b7e4d2a91c05"
down_revision: str | None = "a3c9e1f2b7d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UTC_DT = app.models.tables.UTCDateTime(timezone=True)
JSON_T = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "browser_handoffs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("application_id", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("detail", sa.String(length=500), nullable=False),
        sa.Column("code_length", sa.Integer(), nullable=True),
        sa.Column("code_sent_to", sa.String(length=200), nullable=True),
        sa.Column("code_attempts", sa.Integer(), nullable=False),
        sa.Column("code_error", sa.String(length=300), nullable=True),
        sa.Column("window", sa.Boolean(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False),
        sa.Column("submit_clicked", sa.Boolean(), nullable=False),
        sa.Column("viewer_seen_at", UTC_DT, nullable=True),
        sa.Column("deadline", UTC_DT, nullable=False),
        sa.Column("resolved_at", UTC_DT, nullable=True),
        sa.Column("outcome", sa.String(length=300), nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("updated_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(["application_id"], ["applications.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_browser_handoffs_application_id", "browser_handoffs", ["application_id"])
    op.create_index("ix_browser_handoffs_status", "browser_handoffs", ["status"])
    op.create_table(
        "browser_handoff_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("handoff_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("payload", JSON_T, nullable=False),
        sa.Column("consumed_at", UTC_DT, nullable=True),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.ForeignKeyConstraint(["handoff_id"], ["browser_handoffs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_browser_handoff_events_handoff_id", "browser_handoff_events", ["handoff_id"])
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=12), nullable=False),
        sa.Column("created_at", UTC_DT, nullable=False),
        sa.Column("last_used_at", UTC_DT, nullable=True),
        sa.Column("revoked_at", UTC_DT, nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )


def downgrade() -> None:
    op.drop_table("api_tokens")
    op.drop_index("ix_browser_handoff_events_handoff_id", table_name="browser_handoff_events")
    op.drop_table("browser_handoff_events")
    op.drop_index("ix_browser_handoffs_status", table_name="browser_handoffs")
    op.drop_index("ix_browser_handoffs_application_id", table_name="browser_handoffs")
    op.drop_table("browser_handoffs")
