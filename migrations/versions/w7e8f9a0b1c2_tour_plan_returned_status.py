"""tour_plan_returned_status

Revision ID: w7e8f9a0b1c2
Revises: v6d7e8f9a0b1
Create Date: 2026-12-14 10:00:00.000000

PREPARED. Tested only on the scratch copy ``mediate_mr_db_copy``; NOT applied to ``mediate_mr_db`` until the
owner explicitly approves.

Adds the ``RETURNED`` plan status (an approver sends a submitted plan back for correction, distinct from a
rejection). Only the ``CK_tpmp_status`` CHECK constraint changes; no table, column or row is added or removed.
Downgrade first turns any RETURNED plan back into REJECTED (the closest older state) so the old constraint holds.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "w7e8f9a0b1c2"
down_revision: str | Sequence[str] | None = "v6d7e8f9a0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "'DRAFT','SUBMITTED','APPROVED','REJECTED'"
NEW = "'DRAFT','SUBMITTED','APPROVED','REJECTED','RETURNED'"


def _swap(values: str) -> None:
    if op.get_bind().dialect.name == "mssql":
        op.execute("ALTER TABLE tp_monthly_plans DROP CONSTRAINT CK_tpmp_status")
        op.execute(f"ALTER TABLE tp_monthly_plans ADD CONSTRAINT CK_tpmp_status CHECK (status IN ({values}))")
    else:  # SQLite (tests): the table is rebuilt in batch mode
        with op.batch_alter_table("tp_monthly_plans") as batch:
            batch.drop_constraint("CK_tpmp_status", type_="check")
            batch.create_check_constraint("CK_tpmp_status", f"status IN ({values})")


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    op.execute("UPDATE tp_monthly_plans SET status = 'REJECTED' WHERE status = 'RETURNED'")
    _swap(OLD)
