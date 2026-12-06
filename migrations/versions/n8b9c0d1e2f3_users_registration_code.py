"""users_registration_code

Revision ID: n8b9c0d1e2f3
Revises: m7a8b9c0d1e2
Create Date: 2026-12-06 12:00:00.000000

Adds ``users.registration_code`` (VARCHAR(20), nullable) with a filtered UNIQUE index (one user per code; any
number of users may have none). It becomes the single place the Registration Code is stored and looked up
(sign-in = registration_code + mobile).

Data: existing codes are COPIED from ``employee_profiles.reg_code`` for users that have one and are not deleted;
nothing is removed. The old ``employee_profiles.reg_code`` column and its unique index are left in place as a
legacy copy (no longer read or written by the application); dropping them is a separate, later decision.

Downgrade copies the codes back to ``employee_profiles.reg_code`` where that is empty, then drops the index
and the column. Re-running upgrade is safe (column/index existence is checked; backfill only fills NULLs).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "n8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "m7a8b9c0d1e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "uq_users_registration_code"


def _has_column() -> bool:
    insp = sa.inspect(op.get_bind())
    return "registration_code" in {c["name"] for c in insp.get_columns("users")}


def _has_index() -> bool:
    insp = sa.inspect(op.get_bind())
    return INDEX_NAME in {i["name"] for i in insp.get_indexes("users")}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_column():
        op.add_column("users", sa.Column("registration_code", sa.String(length=20), nullable=True))

    # copy existing codes (only into still-empty cells, only for live users, only if the profile column exists)
    insp = sa.inspect(bind)
    if insp.has_table("employee_profiles") and "reg_code" in {c["name"] for c in insp.get_columns("employee_profiles")}:
        bind.execute(
            sa.text(
                "UPDATE users SET registration_code = ("
                "SELECT p.reg_code FROM employee_profiles p WHERE p.user_id = users.id) "
                "WHERE registration_code IS NULL AND is_deleted = :f AND EXISTS ("
                "SELECT 1 FROM employee_profiles p WHERE p.user_id = users.id AND p.reg_code IS NOT NULL "
                "AND LEN(p.reg_code) <= 20)"
                if bind.dialect.name == "mssql"
                else "UPDATE users SET registration_code = ("
                "SELECT p.reg_code FROM employee_profiles p WHERE p.user_id = users.id) "
                "WHERE registration_code IS NULL AND is_deleted = :f AND EXISTS ("
                "SELECT 1 FROM employee_profiles p WHERE p.user_id = users.id AND p.reg_code IS NOT NULL "
                "AND LENGTH(p.reg_code) <= 20)"
            ),
            {"f": False},
        )

    if not _has_index():
        op.create_index(
            INDEX_NAME,
            "users",
            ["registration_code"],
            unique=True,
            sqlite_where=sa.text("registration_code IS NOT NULL"),
            mssql_where=sa.text("registration_code IS NOT NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if (
        _has_column()
        and insp.has_table("employee_profiles")
        and "reg_code" in {c["name"] for c in insp.get_columns("employee_profiles")}
    ):
        # keep the codes: copy back where the legacy column is empty and the code is not already taken there
        bind.execute(
            sa.text(
                "UPDATE employee_profiles SET reg_code = ("
                "SELECT u.registration_code FROM users u WHERE u.id = employee_profiles.user_id) "
                "WHERE reg_code IS NULL AND EXISTS ("
                "SELECT 1 FROM users u WHERE u.id = employee_profiles.user_id AND u.registration_code IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM employee_profiles q WHERE q.reg_code = u.registration_code))"
            )
        )
    if _has_index():
        op.drop_index(INDEX_NAME, table_name="users")
    if _has_column():
        op.drop_column("users", "registration_code")
