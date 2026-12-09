"""employee_territory_mappings

Revision ID: q1e2f3a4b5c6
Revises: p0d1e2f3a4b5
Create Date: 2026-12-10 16:00:00.000000

PREPARED, NOT YET APPLIED to SQL Server (waiting for owner approval).

Adds ONE new table, ``employee_territory_mappings``: employee -> Territory Master mapping with parent /
reference territory, manager snapshot, designation, ref code, location switch, live-trackable and geo-fence flags,
effective date and history (closed rows are kept; a filtered unique index allows only one ACTIVE row per
employee).

Why a new table and not new columns on ``user_territory_assignments``: that table points at the old
``territories`` table (``territory_id`` NOT NULL) and is read by login, tours and scoping. Pointing it at
Territory Master would need ALTER COLUMN on a live table. This migration is purely additive and touches no
existing table or row. ``manager_mr_assignments`` stays the single source for manager links.

Downgrade drops the new table only. Re-running upgrade is safe (created only if missing).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "q1e2f3a4b5c6"
down_revision: str | Sequence[str] | None = "p0d1e2f3a4b5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "employee_territory_mappings"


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
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("territory_id", sa.BigInteger(), sa.ForeignKey("territory_masters.id"), nullable=False),
        sa.Column("parent_territory_id", sa.BigInteger(), sa.ForeignKey("territory_masters.id"), nullable=True),
        sa.Column("ref_territory_id", sa.BigInteger(), sa.ForeignKey("territory_masters.id"), nullable=True),
        sa.Column("manager_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("designation_id", sa.BigInteger(), sa.ForeignKey("designations.id"), nullable=True),
        sa.Column("ref_code", sa.String(50), nullable=True),
        sa.Column("location_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_live_trackable", sa.Boolean(), nullable=False),
        sa.Column("geofence_enabled", sa.Boolean(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unassigned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(f"ix_{TABLE}_client_uuid", TABLE, ["client_uuid"], unique=True)
    for col in ("employee_id", "territory_id", "parent_territory_id", "manager_id"):
        op.create_index(f"ix_{TABLE}_{col}", TABLE, [col])
    op.create_index(
        "uq_etm_active_employee",
        TABLE,
        ["employee_id"],
        unique=True,
        mssql_where=sa.text("is_active = 1"),
    )


def downgrade() -> None:
    op.drop_table(TABLE)
