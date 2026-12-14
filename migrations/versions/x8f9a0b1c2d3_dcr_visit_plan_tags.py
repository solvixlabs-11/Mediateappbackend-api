"""dcr_visit_plan_tags

Revision ID: x8f9a0b1c2d3
Revises: w7e8f9a0b1c2
Create Date: 2026-12-14 23:30:00.000000

PREPARED. Tested only on throw-away SQLite databases (the test suite and a scratch file). NOT applied to any real
database until the owner explicitly approves.

Links each visit to the Monthly Tour Plan. Adds four NULLABLE columns to ``dcr_visits``:

* ``plan_entry_id``  -> ``tp_plan_entries.id``: the APPROVED plan day the visit fell on (NULL if none);
* ``visit_area_id``  -> ``areas.id``: snapshot of the customer's area when the visit was recorded;
* ``is_off_plan``    : NULL = not evaluated (Admin, hospital, every visit recorded before this revision);
* ``off_plan_reason``: NO_APPROVED_PLAN / NOT_WORKING_DAY / AREA_NOT_AUTHORISED / CUSTOMER_AREA_MISSING /
  TOUR_AREA_MISMATCH (same codes as Tour Plan enforcement).

Additive only: no existing row, column or constraint is changed, and existing visits are NOT back-filled (a back-fill
would have to guess the plan that applied at the time; it can be a separate, reviewed step). The foreign keys have no
ON DELETE action (SQL Server rejects multiple cascade paths); the application clears ``plan_entry_id`` before it
deletes a plan date. Every step checks first, so a re-run or a database that already has a column is safe.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "x8f9a0b1c2d3"
down_revision: str | Sequence[str] | None = "w7e8f9a0b1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "dcr_visits"
FKS = (
    ("fk_dcr_visits_plan_entry_id", "plan_entry_id", "tp_plan_entries"),
    ("fk_dcr_visits_visit_area_id", "visit_area_id", "areas"),
)
INDEXES = (("ix_dcr_visits_plan_entry_id", "plan_entry_id"), ("ix_dcr_visits_visit_area_id", "visit_area_id"))


def _insp() -> sa.engine.reflection.Inspector:
    return sa.inspect(op.get_bind())


def _columns() -> set[str]:
    return {c["name"] for c in _insp().get_columns(TABLE)}


def _has_fk(column: str, referred: str) -> bool:
    return any(fk["constrained_columns"] == [column] and fk["referred_table"] == referred
               for fk in _insp().get_foreign_keys(TABLE))


def _has_index(name: str, column: str) -> bool:
    return any(ix["name"] == name or list(ix["column_names"]) == [column] for ix in _insp().get_indexes(TABLE))


def _new_columns() -> list[sa.Column]:
    return [
        sa.Column("plan_entry_id", sa.BigInteger(), nullable=True),
        sa.Column("visit_area_id", sa.BigInteger(), nullable=True),
        sa.Column("is_off_plan", sa.Boolean(), nullable=True),
        sa.Column("off_plan_reason", sa.String(length=30), nullable=True),
    ]


def upgrade() -> None:
    existing = _columns()
    missing = [c for c in _new_columns() if c.name not in existing]
    fks = [fk for fk in FKS if not _has_fk(fk[1], fk[2])]
    if op.get_bind().dialect.name == "sqlite":
        # SQLite cannot add a foreign key to an existing table: the table is rebuilt in batch mode
        with op.batch_alter_table(TABLE) as batch:
            for col in missing:
                batch.add_column(col)
            for name, column, referred in fks:
                batch.create_foreign_key(name, referred, [column], ["id"])
    else:
        for col in missing:
            op.add_column(TABLE, col)
        for name, column, referred in fks:
            op.create_foreign_key(name, TABLE, referred, [column], ["id"])
    for name, column in INDEXES:
        if not _has_index(name, column):
            op.create_index(name, TABLE, [column], unique=False)


def downgrade() -> None:
    for name, column in INDEXES:
        if _has_index(name, column):
            op.drop_index(name, table_name=TABLE)
    present = _columns()
    if op.get_bind().dialect.name == "sqlite":
        with op.batch_alter_table(TABLE) as batch:
            for name, column, referred in FKS:
                if _has_fk(column, referred):
                    batch.drop_constraint(name, type_="foreignkey")
            for col in _new_columns():
                if col.name in present:
                    batch.drop_column(col.name)
    else:
        for name, column, referred in FKS:
            if _has_fk(column, referred):
                op.drop_constraint(name, TABLE, type_="foreignkey")
        for col in _new_columns():
            if col.name in present:
                op.drop_column(TABLE, col.name)
