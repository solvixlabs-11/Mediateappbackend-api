"""districts_table

Revision ID: s3a4b5c6d7e8
Revises: r2f3a4b5c6d7
Create Date: 2026-12-13 12:00:00.000000

PREPARED, NOT YET APPLIED to SQL Server (run `alembic upgrade head` after owner approval).

Adds the missing District level so the hierarchy can be State -> District -> City -> Area:

* NEW table ``districts`` (state_id FK -> states, name, lgd_code), unique per (state_id, name);
* NEW nullable column ``cities.district_id`` FK -> districts, plus an index.

Purely additive. No existing table is dropped, no existing column is changed, and NO DATA IS MOVED:
``cities.district_id`` stays NULL for every existing city, and the 110 flat ``master_items``
(type = 'DISTRICT') rows are left exactly as they are. Moving them into ``districts`` and linking
cities is a separate, explicitly approved data step (see the notes below).

Notes for the data step (not part of this migration)
* A city can appear under more than one district in the client export (21 such cities), so the
  city -> district link must be decided per city; it must not be guessed.
* Companion code change: add a ``District`` model, ``City.district_id`` / ``City.district`` and
  the masters schema/router/web District page switched from ``master_items`` to ``districts``.
  ``new write endpoints must be added to core/rbac.py allow-list``.

Re-running upgrade is safe (objects are created only if missing). Downgrade drops the column, its
index and foreign key, then the table; the districts table must be empty of needed data first.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "s3a4b5c6d7e8"
down_revision: str | Sequence[str] | None = "r2f3a4b5c6d7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "districts"
FK_NAME = "fk_cities_district_id_districts"
IX_NAME = "ix_cities_district_id"


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if TABLE not in insp.get_table_names():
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
            sa.Column("state_id", sa.BigInteger(), sa.ForeignKey("states.id", ondelete="CASCADE"), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("lgd_code", sa.String(10), nullable=True),
            sa.UniqueConstraint("state_id", "name", name="uq_districts_state_name"),
        )
        op.create_index(f"ix_{TABLE}_client_uuid", TABLE, ["client_uuid"], unique=True)
        op.create_index(f"ix_{TABLE}_state_id", TABLE, ["state_id"])
        op.create_index(f"ix_{TABLE}_name", TABLE, ["name"])

    city_cols = {c["name"] for c in insp.get_columns("cities")}
    if "district_id" not in city_cols:
        # Nullable on purpose: existing cities keep working and are linked later by the data step.
        # batch_alter_table runs plain ALTERs on SQL Server and a copy-and-move on SQLite (tests).
        with op.batch_alter_table("cities") as batch:
            batch.add_column(sa.Column("district_id", sa.BigInteger(), nullable=True))
            batch.create_foreign_key(FK_NAME, TABLE, ["district_id"], ["id"])
            batch.create_index(IX_NAME, ["district_id"])


def downgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "district_id" in {c["name"] for c in insp.get_columns("cities")}:
        with op.batch_alter_table("cities") as batch:
            batch.drop_index(IX_NAME)
            batch.drop_constraint(FK_NAME, type_="foreignkey")
            batch.drop_column("district_id")
    if TABLE in insp.get_table_names():
        op.drop_table(TABLE)
