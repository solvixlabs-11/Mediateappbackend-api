"""dedicated_master_tables

Revision ID: o9c0d1e2f3a4
Revises: n8b9c0d1e2f3
Create Date: 2026-12-10 12:00:00.000000

Creates three dedicated master tables: ``designations``, ``qualifications`` and ``specializations``.

Data: the live rows of those three types are COPIED from ``master_items`` into the new tables, then the
originals are SOFT-deleted (``is_deleted = 1``) -- nothing is physically removed. Doctors keep storing
qualification / specialization as plain text, so no other table changes.

Downgrade un-deletes the originals in ``master_items`` and drops the three tables (edits made only in the
new tables are lost). Re-running upgrade is safe: tables are created only if missing and rows are copied
only into empty tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "o9c0d1e2f3a4"
down_revision: str | Sequence[str] | None = "n8b9c0d1e2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = {
    "designations": "DESIGNATION",
    "qualifications": "QUALIFICATION",
    "specializations": "SPECIALIZATION",
}
COPY_COLUMNS = (
    "client_uuid, created_at, updated_at, created_by, updated_by, is_active, is_deleted, "
    "row_version, code, name, description, sort_order"
)


def _create(table: str) -> None:
    op.create_table(
        table,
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
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(255), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False),
    )
    op.create_index(f"ix_{table}_client_uuid", table, ["client_uuid"], unique=True)
    op.create_index(f"ix_{table}_code", table, ["code"], unique=True)


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    for table, item_type in TABLES.items():
        if table not in existing:
            _create(table)
        empty = bind.execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar() == 0
        if empty:
            bind.execute(
                sa.text(
                    f"INSERT INTO {table} ({COPY_COLUMNS}) "
                    f"SELECT {COPY_COLUMNS} FROM master_items "
                    "WHERE type = :t AND is_deleted = 0"
                ),
                {"t": item_type},
            )
            bind.execute(
                sa.text(
                    "UPDATE master_items SET is_deleted = 1, is_active = 0 "
                    "WHERE type = :t AND is_deleted = 0"
                ),
                {"t": item_type},
            )


def downgrade() -> None:
    bind = op.get_bind()
    for table, item_type in TABLES.items():
        bind.execute(
            sa.text("UPDATE master_items SET is_deleted = 0, is_active = 1 WHERE type = :t"),
            {"t": item_type},
        )
        op.drop_table(table)
