"""meeting_details

Revision ID: k5e6f7a8b9c0
Revises: j4d5e6f7a8b9
Create Date: 2026-12-05 15:00:00.000000

Adds a nullable `details` JSON column to `meetings` for type-specific fields of the
Conference / Staff / Manager meeting types. Additive and reversible; existing rows get NULL.
NOT YET APPLIED - awaiting owner approval.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "k5e6f7a8b9c0"
down_revision: str | Sequence[str] | None = "j4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return insp.has_table(table) and column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    if not _has_column("meetings", "details"):
        op.add_column("meetings", sa.Column("details", sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column("meetings", "details"):
        op.drop_column("meetings", "details")
