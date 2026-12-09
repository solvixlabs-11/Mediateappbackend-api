"""territory_master_table

Revision ID: p0d1e2f3a4b5
Revises: o9c0d1e2f3a4
Create Date: 2026-12-10 14:00:00.000000

Creates ``territory_masters`` (Code, Name, Remarks, Is Pool, Ref. Unique Code). It is separate from the
operational ``territories`` table, which is not touched. Rows are loaded by the seeder
(``python -m seed.seed_all --only territory_master``), not by this migration.

Downgrade drops the table. Re-running upgrade is safe (created only if missing).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p0d1e2f3a4b5"
down_revision: str | Sequence[str] | None = "o9c0d1e2f3a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "territory_masters"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("client_uuid", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("row_version", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(50), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("remarks", sa.String(255), nullable=True),
        sa.Column("is_pool", sa.Boolean(), nullable=False),
        sa.Column("ref_unique_code", sa.String(50), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
    )
    op.create_index(f"ix_{TABLE}_client_uuid", TABLE, ["client_uuid"], unique=True)
    op.create_index(f"ix_{TABLE}_code", TABLE, ["code"], unique=True)
    op.create_index(f"ix_{TABLE}_name", TABLE, ["name"])


def downgrade() -> None:
    op.drop_table(TABLE)
