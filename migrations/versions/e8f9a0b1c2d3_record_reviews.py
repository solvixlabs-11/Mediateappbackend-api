"""record_reviews

Revision ID: e8f9a0b1c2d3
Revises: d7e8f9a0b1c2
Create Date: 2026-12-01 12:00:00.000000

Additive only: a new table holding Manager/Admin approve/reject decisions on attendance and visit submissions.
Submitted records are never modified; each decision is its own row, so history is preserved.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8f9a0b1c2d3"
down_revision: str | Sequence[str] | None = "d7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Idempotent: safe to re-run if the table was already created."""
    if sa.inspect(op.get_bind()).has_table("record_reviews"):
        return
    op.create_table(
        "record_reviews",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("entity_type", sa.String(20), nullable=False),
        sa.Column("entity_id", sa.Integer, nullable=False),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reviewer_id", sa.BigInteger, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("comments", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_record_reviews_id", "record_reviews", ["id"])
    op.create_index("ix_record_reviews_entity_type", "record_reviews", ["entity_type"])
    op.create_index("ix_record_reviews_entity_id", "record_reviews", ["entity_id"])
    op.create_index("ix_record_reviews_owner_id", "record_reviews", ["owner_id"])
    op.create_index("ix_record_reviews_reviewer_id", "record_reviews", ["reviewer_id"])
    op.create_index("ix_record_reviews_created_at", "record_reviews", ["created_at"])


def downgrade() -> None:
    op.drop_table("record_reviews")
