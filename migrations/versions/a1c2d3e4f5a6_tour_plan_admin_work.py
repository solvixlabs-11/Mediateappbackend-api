"""tour_plan_admin_work

Revision ID: a1c2d3e4f5a6
Revises: z0b1c2d3e4f5
Create Date: 2026-12-18 09:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner approves.

Monthly Tour Plan: the day type WEEKLY_OFF is replaced by ADMIN_WORK (the employee works at the office / with
admin that day). The weekly-off settings (``tour_plan.weekly_off_days`` / ``alternate_saturday_offs``) now
pre-fill those dates as ADMIN_WORK.

1. ``tp_plan_entries.day_type``: every WEEKLY_OFF row becomes ADMIN_WORK.
2. ``CK_tpe_day_type``: WEEKLY_OFF swapped for ADMIN_WORK.

Downgrade turns ADMIN_WORK rows back into WEEKLY_OFF and restores the old constraint.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "a1c2d3e4f5a6"
down_revision: str | Sequence[str] | None = "z0b1c2d3e4f5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_DAY_TYPES = "'WORKING', 'WEEKLY_OFF', 'HOLIDAY', 'LEAVE', 'MEETING'"
NEW_DAY_TYPES = "'WORKING', 'ADMIN_WORK', 'HOLIDAY', 'LEAVE', 'MEETING'"
BOTH_DAY_TYPES = "'WORKING', 'WEEKLY_OFF', 'ADMIN_WORK', 'HOLIDAY', 'LEAVE', 'MEETING'"


def _sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _swap_day_types(values: str) -> None:
    if _sqlite():
        with op.batch_alter_table("tp_plan_entries") as batch:
            batch.drop_constraint("CK_tpe_day_type", type_="check")
            batch.create_check_constraint("CK_tpe_day_type", f"day_type IN ({values})")
    else:
        op.execute("ALTER TABLE tp_plan_entries DROP CONSTRAINT CK_tpe_day_type")
        op.execute(f"ALTER TABLE tp_plan_entries ADD CONSTRAINT CK_tpe_day_type CHECK (day_type IN ({values}))")


def upgrade() -> None:
    # widen first so the UPDATE passes the constraint, then narrow to the new list
    _swap_day_types(BOTH_DAY_TYPES)
    op.execute("UPDATE tp_plan_entries SET day_type = 'ADMIN_WORK' WHERE day_type = 'WEEKLY_OFF'")
    _swap_day_types(NEW_DAY_TYPES)


def downgrade() -> None:
    _swap_day_types(BOTH_DAY_TYPES)
    op.execute("UPDATE tp_plan_entries SET day_type = 'WEEKLY_OFF' WHERE day_type = 'ADMIN_WORK'")
    _swap_day_types(OLD_DAY_TYPES)
