"""employee_area_assignments

Revision ID: u5c6d7e8f9a0
Revises: t4b5c6d7e8f9
Create Date: 2026-12-13 18:00:00.000000

PREPARED, NOT YET APPLIED to any database (waiting for owner approval; test on a scratch SQL Server first).

Adds ONE new table, ``employee_area_assignments``: which working areas Admin has given to an MR or Manager, with
full history. Purely additive: no existing table, column or row is touched, and NOTHING is assigned or migrated
automatically (the employee-to-area data is supplied and verified separately).

* real foreign keys to ``users`` (employee, assigned_by, unassigned_by) and ``areas``;
* ONE active row per (employee, area): a filtered unique index on ``is_active = 1``;
* ``is_active`` and ``unassigned_at/by`` cannot disagree (CHECK); rows are never deleted (CHECK ``is_deleted = 0``).

Standalone on purpose: it depends only on ``users`` and ``areas``, so the Tour Plan tables (next revision) point at
it and never the other way round (no circular dependency). Re-running upgrade is safe (created only if missing).
Downgrade drops only this table and refuses to run while it holds rows, so history is never lost silently.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "u5c6d7e8f9a0"
down_revision: str | Sequence[str] | None = "t4b5c6d7e8f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "employee_area_assignments"


def _where(condition: str) -> dict[str, sa.TextClause]:
    return {"sqlite_where": sa.text(condition), "mssql_where": sa.text(condition)}


def upgrade() -> None:
    bind = op.get_bind()
    offline = op.get_context().as_sql
    if not offline and TABLE in sa.inspect(bind).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("client_uuid", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("area_id", sa.BigInteger(), sa.ForeignKey("areas.id"), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("assigned_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("unassigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unassigned_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("notes", sa.String(500), nullable=True),
        sa.CheckConstraint(
            "(is_active = 1 AND unassigned_at IS NULL AND unassigned_by IS NULL)"
            " OR (is_active = 0 AND unassigned_at IS NOT NULL AND unassigned_by IS NOT NULL)",
            name="CK_eaa_state",
        ),
        sa.CheckConstraint("is_deleted = 0", name="CK_eaa_not_deleted"),
    )
    op.create_index("ix_employee_area_assignments_client_uuid", TABLE, ["client_uuid"], unique=True,
                    **_where("client_uuid IS NOT NULL"))
    op.create_index("UX_eaa_active_employee_area", TABLE, ["employee_id", "area_id"], unique=True,
                    **_where("is_active = 1"))
    op.create_index("IX_eaa_area_active", TABLE, ["area_id", "is_active"])
    op.create_index("IX_eaa_employee_active", TABLE, ["employee_id", "is_active"])


def downgrade() -> None:
    bind = op.get_bind()
    if not op.get_context().as_sql:
        if TABLE not in sa.inspect(bind).get_table_names():
            return
        if bind.execute(sa.text(f"SELECT COUNT(*) FROM {TABLE}")).scalar():
            raise RuntimeError(
                f"{TABLE} holds assignment history; refusing to drop it. Export or archive it first, "
                "then remove the rows deliberately before downgrading."
            )
    op.drop_table(TABLE)
