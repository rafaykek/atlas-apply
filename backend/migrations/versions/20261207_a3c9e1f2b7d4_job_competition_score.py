"""jobs.competition_score: estimated competition for the opening (0-100, higher = fewer applicants)

Revision ID: a3c9e1f2b7d4
Revises: 80f9dd42af9f
Create Date: 2026-12-07 15:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3c9e1f2b7d4"
down_revision: str | None = "80f9dd42af9f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.add_column(sa.Column("competition_score", sa.Float(), nullable=True))
        batch_op.create_index(batch_op.f("ix_jobs_competition_score"), ["competition_score"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_jobs_competition_score"))
        batch_op.drop_column("competition_score")
