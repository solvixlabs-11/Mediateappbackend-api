"""remove_daily_planned_visits

Revision ID: d7e1f2a3b4c5
Revises: a1c2d3e4f5a6
Create Date: 2026-12-21 23:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner runs it.

The separate daily "Visits & Plan" pre-call planning feature is removed (the Monthly Tour Plan covers planning).

1. ``dcr_visits.planned_visit_id``: its foreign key(s), index(es) and the column are dropped. The visits themselves
   are kept unchanged.
2. ``planned_visits``: the table is dropped (with its own indexes and foreign keys to users/customers).

Nothing else is touched: Monthly Tour Plan tables, DCR visits, follow-ups, attendance and customers stay as they are.

Downgrade recreates the empty table and the empty column (with its foreign key). The dropped plan rows and the
visit-to-plan links are NOT restored; take a backup first if they are needed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7e1f2a3b4c5"
down_revision: str | Sequence[str] | None = "a1c2d3e4f5a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK_NAME = "fk_dcr_visits_planned_visit_id"


def _inspector() -> sa.engine.reflection.Inspector:
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _inspector().has_table(name)


def _has_column(table: str, column: str) -> bool:
    return _has_table(table) and any(c["name"] == column for c in _inspector().get_columns(table))


def _sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _drop_visit_link_column() -> None:
    if not _has_column("dcr_visits", "planned_visit_id"):
        return
    insp = _inspector()
    fks = [fk["name"] for fk in insp.get_foreign_keys("dcr_visits") if fk["constrained_columns"] == ["planned_visit_id"]]
    idxs = [ix["name"] for ix in insp.get_indexes("dcr_visits") if ix["column_names"] == ["planned_visit_id"]]

    if _sqlite():
        # SQLite cannot drop a column that a constraint uses: rebuild the table without it (batch mode).
        with op.batch_alter_table("dcr_visits", recreate="always") as batch:
            for name in idxs:
                batch.drop_index(name)
            batch.drop_column("planned_visit_id")
        return

    for name in fks:
        if name:  # SQL Server reports the system-generated name, e.g. FK__dcr_visit__plann__27F8EE98
            op.drop_constraint(name, "dcr_visits", type_="foreignkey")
    for name in idxs:
        op.drop_index(name, table_name="dcr_visits")
    if op.get_bind().dialect.name == "mssql":
        # a DEFAULT constraint on the column would also block DROP COLUMN
        op.execute(
            """
            DECLARE @df sysname;
            SELECT @df = dc.name FROM sys.default_constraints dc
              JOIN sys.columns c ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id
             WHERE dc.parent_object_id = OBJECT_ID('dcr_visits') AND c.name = 'planned_visit_id';
            IF @df IS NOT NULL EXEC('ALTER TABLE dcr_visits DROP CONSTRAINT ' + @df);
            """
        )
    op.drop_column("dcr_visits", "planned_visit_id")


def upgrade() -> None:
    _drop_visit_link_column()
    if _has_table("planned_visits"):
        op.drop_table("planned_visits")


def downgrade() -> None:
    if not _has_table("planned_visits"):
        op.create_table(
            "planned_visits",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("plan_date", sa.Date(), nullable=False),
            sa.Column("customer_type", sa.String(length=50), nullable=False),
            sa.Column("doctor_id", sa.Integer(), sa.ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True),
            sa.Column("chemist_id", sa.Integer(), sa.ForeignKey("chemists.id", ondelete="SET NULL"), nullable=True),
            sa.Column("hospital_id", sa.Integer(), sa.ForeignKey("hospitals.id", ondelete="SET NULL"), nullable=True),
            sa.Column("stockist_id", sa.Integer(), sa.ForeignKey("stockists.id", ondelete="SET NULL"), nullable=True),
            sa.Column("priority", sa.String(length=50), server_default="MEDIUM", nullable=False),
            sa.Column("visit_purpose", sa.String(length=255), nullable=True),
            sa.Column("status", sa.String(length=50), server_default="PLANNED", nullable=False),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("client_uuid", sa.String(length=64), nullable=True),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_by_id", sa.Integer(), nullable=True),
            sa.Column("deletion_reason", sa.Text(), nullable=True),
            sa.Column("deletion_token", sa.String(length=100), nullable=True),
        )
        op.create_index("ix_planned_visits_user_id", "planned_visits", ["user_id"])
        op.create_index("ix_planned_visits_plan_date", "planned_visits", ["plan_date"])
        op.create_index("ix_planned_visits_status", "planned_visits", ["status"])
        op.create_index("ix_planned_visits_client_uuid", "planned_visits", ["client_uuid"], unique=True)
    if not _has_column("dcr_visits", "planned_visit_id"):
        with op.batch_alter_table("dcr_visits") as batch:
            batch.add_column(sa.Column("planned_visit_id", sa.Integer(), nullable=True))
            batch.create_foreign_key(FK_NAME, "planned_visits", ["planned_visit_id"], ["id"], ondelete="SET NULL")
            batch.create_index("ix_dcr_visits_planned_visit_id", ["planned_visit_id"])
