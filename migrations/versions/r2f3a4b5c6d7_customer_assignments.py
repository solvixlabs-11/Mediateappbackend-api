"""customer_assignments

Revision ID: r2f3a4b5c6d7
Revises: q1e2f3a4b5c6
Create Date: 2026-12-12 12:00:00.000000

PREPARED, NOT YET APPLIED to SQL Server (waiting for owner approval).

Adds ONE new table, ``customer_assignments``: which MR or Manager a Doctor / Chemist / Stockist is assigned to,
with full history. Purely additive: no existing table, column or row is touched, nothing is assigned
automatically, and ``created_by`` on the customer tables stays the original creator.

* three real foreign keys (doctor_id / chemist_id / stockist_id), exactly one set (CHECK);
* ONE active assignment per customer (three filtered unique indexes on ``is_active = 1``);
* ``is_active`` and ``unassigned_at`` cannot disagree (CHECK);
* SQL Server only: a trigger requires the employee to be an active MR/MANAGER and an ADMIN-source assigner to be
  an ADMIN / ERP ADMIN (a CHECK cannot read another table).

Mirrors ``01_create_customer_assignments.sql``; keep both identical. Re-running upgrade is safe (created only if
missing). Downgrade drops the trigger and the table only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "r2f3a4b5c6d7"
down_revision: str | Sequence[str] | None = "q1e2f3a4b5c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "customer_assignments"

TRIGGER = """
CREATE OR ALTER TRIGGER dbo.trg_customer_assignments_guard
ON dbo.customer_assignments
AFTER INSERT, UPDATE
AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (
        SELECT 1 FROM inserted i
        JOIN dbo.users u ON u.id = i.employee_id
        JOIN dbo.roles r ON r.id = u.role_id
        WHERE i.is_active = 1
          AND (r.code NOT IN ('MR','MANAGER') OR u.is_deleted = 1 OR u.is_active = 0))
    BEGIN
        RAISERROR('customer_assignments: employee must be an active MR or MANAGER.', 16, 1);
        ROLLBACK TRANSACTION; RETURN;
    END
    IF EXISTS (
        SELECT 1 FROM inserted i
        JOIN dbo.users u ON u.id = i.assigned_by
        JOIN dbo.roles r ON r.id = u.role_id
        WHERE i.assignment_source = 'ADMIN' AND r.code NOT IN ('ADMIN','ERP ADMIN'))
    BEGIN
        RAISERROR('customer_assignments: only an ADMIN can perform an ADMIN assignment.', 16, 1);
        ROLLBACK TRANSACTION; RETURN;
    END
END
"""


def _where(condition: str) -> dict[str, sa.TextClause]:
    return {"sqlite_where": sa.text(condition), "mssql_where": sa.text(condition)}


def upgrade() -> None:
    bind = op.get_bind()
    offline = op.get_context().as_sql  # `alembic upgrade --sql` has no connection to inspect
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
        sa.Column("customer_type", sa.String(20), nullable=False),
        sa.Column("doctor_id", sa.BigInteger(), sa.ForeignKey("doctors.id"), nullable=True),
        sa.Column("chemist_id", sa.BigInteger(), sa.ForeignKey("chemists.id"), nullable=True),
        sa.Column("stockist_id", sa.BigInteger(), sa.ForeignKey("stockists.id"), nullable=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("assigned_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("unassigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unassigned_by", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("assignment_source", sa.String(20), nullable=False, server_default="ADMIN"),
        sa.Column("notes", sa.String(500), nullable=True),
        sa.CheckConstraint(
            "(customer_type = 'DOCTOR' AND doctor_id IS NOT NULL AND chemist_id IS NULL AND stockist_id IS NULL)"
            " OR (customer_type = 'CHEMIST' AND chemist_id IS NOT NULL AND doctor_id IS NULL AND stockist_id IS NULL)"
            " OR (customer_type = 'STOCKIST' AND stockist_id IS NOT NULL AND doctor_id IS NULL AND chemist_id IS NULL)",
            name="CK_ca_one_customer",
        ),
        sa.CheckConstraint(
            "(is_active = 1 AND unassigned_at IS NULL AND unassigned_by IS NULL)"
            " OR (is_active = 0 AND unassigned_at IS NOT NULL)",
            name="CK_ca_state",
        ),
        sa.CheckConstraint("assignment_source IN ('ADMIN','ON_CREATE')", name="CK_ca_source"),
        sa.CheckConstraint("is_deleted = 0", name="CK_ca_not_deleted"),
    )
    op.create_index("ix_customer_assignments_client_uuid", TABLE, ["client_uuid"], unique=True,
                    **_where("client_uuid IS NOT NULL"))
    for col in ("doctor_id", "chemist_id", "stockist_id"):
        name = col.removesuffix("_id")
        op.create_index(f"UX_ca_active_{name}", TABLE, [col], unique=True, **_where(f"is_active = 1 AND {col} IS NOT NULL"))
        op.create_index(f"IX_ca_{name}_hist", TABLE, [col], **_where(f"{col} IS NOT NULL"))
    op.create_index("IX_ca_employee_active", TABLE, ["employee_id", "is_active"])
    if bind.dialect.name == "mssql":
        op.execute(sa.text(TRIGGER))


def downgrade() -> None:
    bind = op.get_bind()
    if not op.get_context().as_sql and TABLE not in sa.inspect(bind).get_table_names():
        return
    if bind.dialect.name == "mssql":
        op.execute(sa.text("DROP TRIGGER IF EXISTS dbo.trg_customer_assignments_guard"))
    op.drop_table(TABLE)
