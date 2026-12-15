"""dcr_visit_photos

Revision ID: z0b1c2d3e4f5
Revises: y9a0b1c2d3e4
Create Date: 2026-12-15 15:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner approves.

Adds one table that links a visit to its photo (a normal ``files`` row). Additive: nothing existing changes.
``file_id`` and ``uploaded_by`` have no ON DELETE action (SQL Server rejects multiple cascade paths); only the
visit link cascades, and the app never hard-deletes visits. Safe to re-run.
Ids are BIGINT like ``dcr_visits.id`` / ``files.id`` / ``users.id`` in the real SQL Server database.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "z0b1c2d3e4f5"
down_revision: str | Sequence[str] | None = "y9a0b1c2d3e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_BIG = sa.BigInteger().with_variant(sa.Integer, "sqlite")


def upgrade() -> None:
    if "dcr_visit_photos" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "dcr_visit_photos",
        sa.Column("id", _BIG, primary_key=True, autoincrement=True),
        sa.Column("dcr_visit_id", _BIG, sa.ForeignKey("dcr_visits.id", ondelete="CASCADE"), nullable=False),
        sa.Column("file_id", _BIG, sa.ForeignKey("files.id"), nullable=False),
        sa.Column("uploaded_by", _BIG, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("client_upload_uuid", sa.String(64), nullable=False),
        sa.Column("captured_at", sa.DateTime, nullable=True),
        sa.Column("latitude", sa.Float, nullable=True),
        sa.Column("longitude", sa.Float, nullable=True),
        sa.Column("location_accuracy", sa.Float, nullable=True),
        sa.Column("address_text", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("dcr_visit_id", name="uq_dcr_visit_photos_visit"),
        sa.UniqueConstraint("file_id", name="uq_dcr_visit_photos_file"),
        sa.UniqueConstraint("client_upload_uuid", name="uq_dcr_visit_photos_upload"),
    )
    op.create_index("ix_dcr_visit_photos_id", "dcr_visit_photos", ["id"])


def downgrade() -> None:
    if "dcr_visit_photos" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_index("ix_dcr_visit_photos_id", table_name="dcr_visit_photos")
        op.drop_table("dcr_visit_photos")
