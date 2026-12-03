"""dcr_call_purpose

Revision ID: f9a0b1c2d3e4
Revises: e8f9a0b1c2d3
Create Date: 2026-12-01 18:00:00.000000

Additive only: a nullable ``call_purpose`` column (GROUP / REGULAR / REMINDER) on ``dcr_visits``.
Existing visits keep NULL; nothing is rewritten or dropped.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f9a0b1c2d3e4"
down_revision: str | Sequence[str] | None = "e8f9a0b1c2d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Idempotent: safe to re-run if the column was already added."""
    inspector = sa.inspect(op.get_bind())
    if "call_purpose" not in {c["name"] for c in inspector.get_columns("dcr_visits")}:
        op.add_column("dcr_visits", sa.Column("call_purpose", sa.String(20), nullable=True))
    if not any(i["name"] == "ix_dcr_visits_call_purpose" for i in inspector.get_indexes("dcr_visits")):
        op.create_index("ix_dcr_visits_call_purpose", "dcr_visits", ["call_purpose"])


def downgrade() -> None:
    op.drop_index("ix_dcr_visits_call_purpose", table_name="dcr_visits")
    op.drop_column("dcr_visits", "call_purpose")
