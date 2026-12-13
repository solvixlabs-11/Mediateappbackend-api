"""employee_resignation_date

Revision ID: t4b5c6d7e8f9
Revises: s3a4b5c6d7e8
Create Date: 2026-12-13 15:00:00.000000

PREPARED, NOT YET APPLIED to SQL Server (run `alembic upgrade head` after owner approval).

Adds TWO nullable columns to ``employee_profiles``: ``resignation_date`` (text, like dob/doj) and
``designation_status`` (PROPOSED | VERIFIED, review flag for migrated designations). A profile with a
resignation date belongs to a former employee shown under *Employee Records*; the user behind it is inactive
and login-disabled. Purely additive: no existing row or column is touched and nothing is backfilled.

Re-running upgrade is safe (the column is added only if missing). Downgrade drops the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "t4b5c6d7e8f9"
down_revision: str | Sequence[str] | None = "s3a4b5c6d7e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "employee_profiles"
COLUMNS = {"resignation_date": 20, "designation_status": 20}


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    missing = [c for c in COLUMNS if c not in cols]
    if missing:
        with op.batch_alter_table(TABLE) as batch:
            for name in missing:
                batch.add_column(sa.Column(name, sa.String(COLUMNS[name]), nullable=True))


def downgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}
    present = [c for c in COLUMNS if c in cols]
    if present:
        with op.batch_alter_table(TABLE) as batch:
            for name in present:
                batch.drop_column(name)
