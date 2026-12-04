"""remove_expenses_and_product_details

Revision ID: j4d5e6f7a8b9
Revises: i3c4d5e6f7a8
Create Date: 2026-12-05 12:00:00.000000

Forward-only migration for the removal of the Expenses feature and of the legacy
gift/sample product lines on DCR visits. Drops the `expenses`, legacy `expense_payouts` and `dcr_product_details`
tables and deletes the rows that only existed for them (expense approvals, expense
master items, expense permissions and settings). NOT reversible: back up first.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "j4d5e6f7a8b9"
down_revision: str | Sequence[str] | None = "i3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    # Child tables first: `expense_payouts` (legacy) references `expenses`.
    for table_name in ("dcr_product_details", "expense_payouts", "expenses"):
        if _has_table(table_name):
            op.drop_table(table_name)

    if _has_table("approval_requests"):
        if _has_table("approval_history"):
            op.execute(
                "DELETE FROM approval_history WHERE request_id IN "
                "(SELECT id FROM approval_requests WHERE entity_type = 'EXPENSE')"
            )
        op.execute("DELETE FROM approval_requests WHERE entity_type = 'EXPENSE'")
    if _has_table("notifications"):
        op.execute("DELETE FROM notifications WHERE notification_type = 'EXPENSE'")
    if _has_table("master_items"):
        op.execute("DELETE FROM master_items WHERE type = 'EXPENSE_TYPE'")
    if _has_table("app_settings"):
        op.execute("DELETE FROM app_settings WHERE [group] = 'EXPENSE' OR [key] LIKE 'expense.%'")
    if _has_table("role_permissions") and _has_table("permissions"):
        op.execute(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE code LIKE 'expenses:%')"
        )
        op.execute("DELETE FROM permissions WHERE code LIKE 'expenses:%'")


def downgrade() -> None:
    raise NotImplementedError("Forward-only cleanup migration; restore from backup.")
