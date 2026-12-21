"""one_row_rules_and_off_plan_repair

Revision ID: e1a2b3c4d5f6
Revises: d7e1f2a3b4c5
Create Date: 2026-12-22 10:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner runs it.

1. ``attendances``: unique index ``uq_attendances_user_date`` on (user_id, date). One attendance per user per day
   is now guaranteed by the database, also when two punch-ins arrive at the same moment (bug 4).
2. ``leave_balances``: unique index ``uq_leave_balances_user_year`` on (user_id, year): one balance row per user per
   year (bug 10).
3. ``dcr_visits``: repair of visits that kept ``is_off_plan = 0`` after their plan day was removed
   (``plan_entry_id`` NULL). They are set off plan with reason NO_APPROVED_PLAN (bug 11). Read-only check showed
   0 such rows on 2026-12-20; the step is there for safety.

If duplicates already exist, the upgrade stops with a message that lists them and changes nothing: fix them first.

Downgrade drops the two unique indexes. The repaired visit tags are not reverted (they were wrong).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e1a2b3c4d5f6"
down_revision: str | Sequence[str] | None = "d7e1f2a3b4c5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RULES = (
    ("attendances", "uq_attendances_user_date", ("user_id", "date")),
    ("leave_balances", "uq_leave_balances_user_year", ("user_id", "year")),
)


def _has_index(table: str, name: str) -> bool:
    insp = sa.inspect(op.get_bind())
    names = {ix["name"] for ix in insp.get_indexes(table)}
    try:
        names |= {uc["name"] for uc in insp.get_unique_constraints(table)}
    except NotImplementedError:
        pass  # SQL Server: SQLAlchemy cannot list unique constraints; they appear in get_indexes() there anyway
    return name in names


def _duplicates(table: str, cols: tuple[str, ...]) -> list[tuple]:
    c = ", ".join(cols)
    sql = sa.text(f"SELECT {c}, COUNT(*) AS n FROM {table} GROUP BY {c} HAVING COUNT(*) > 1")
    return list(op.get_bind().execute(sql).fetchall())


def upgrade() -> None:
    problems = []
    for table, _name, cols in RULES:
        dups = _duplicates(table, cols)
        if dups:
            shown = "; ".join(", ".join(str(v) for v in row) for row in dups[:20])
            problems.append(f"{table} has {len(dups)} duplicate ({', '.join(cols)}) group(s): {shown}")
    if problems:
        raise RuntimeError("Cannot add the one-row rules; remove the duplicates first. " + " | ".join(problems))

    for table, name, cols in RULES:
        if not _has_index(table, name):
            op.create_index(name, table, list(cols), unique=True)

    op.execute(sa.text(
        "UPDATE dcr_visits SET is_off_plan = 1, off_plan_reason = 'NO_APPROVED_PLAN' "
        "WHERE is_off_plan = 0 AND plan_entry_id IS NULL"
    ))


def downgrade() -> None:
    for table, name, _cols in RULES:
        if _has_index(table, name):
            op.drop_index(name, table_name=table)
