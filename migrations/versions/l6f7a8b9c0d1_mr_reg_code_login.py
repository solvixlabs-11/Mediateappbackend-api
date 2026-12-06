"""mr_reg_code_login

Revision ID: l6f7a8b9c0d1
Revises: k5e6f7a8b9c0
Create Date: 2026-12-05 18:00:00.000000

MR sign-in with Registration Code + registered mobile number.

* Adds ``employee_profiles.login_enabled`` (NOT NULL, default true) so an Admin can pause MR sign-in
  without deactivating the account.
* Rewrites existing ``employee_profiles.reg_code`` values to their canonical form (``med1`` -> ``MED01``,
  blank -> NULL). Values that are not MED codes are left untouched.
* Adds the filtered unique index ``uq_employee_profiles_reg_code`` (``WHERE reg_code IS NOT NULL``;
  supported by SQL Server and SQLite).

Pre-flight: if two profiles share a Registration Code after canonicalisation the upgrade stops before
changing anything, listing the codes, so they can be resolved by an Admin first
(``python scripts/import_mr_login_map.py --report-duplicates``).

Downgrade drops the index and the column. Canonicalised codes are not changed back (the original
spelling is not recorded; the canonical value is the same code).
NOT YET APPLIED - awaiting owner approval.
"""

import re
from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "l6f7a8b9c0d1"
down_revision: str | Sequence[str] | None = "k5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "uq_employee_profiles_reg_code"
# Same rule as app.common.validators.normalize_reg_code (copied: migrations must not import app code).
_REG_CODE = re.compile(r"^MED\s*-?\s*0*(\d{1,6})$")


def _canonical(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    cleaned = value.strip().upper()
    match = _REG_CODE.match(cleaned)
    if not match or int(match.group(1)) == 0:
        return value  # not a MED code: keep as entered
    return f"MED{int(match.group(1)):02d}"


def _has_column(table: str, column: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return insp.has_table(table) and column in {c["name"] for c in insp.get_columns(table)}


def _has_index(table: str, name: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return insp.has_table(table) and name in {i["name"] for i in insp.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("employee_profiles"):
        return

    rows = bind.execute(
        sa.text("SELECT id, reg_code FROM employee_profiles WHERE reg_code IS NOT NULL")
    ).fetchall()
    changes: list[tuple[int, str | None]] = []
    by_code: dict[str, list[int]] = defaultdict(list)
    for row_id, code in rows:
        canonical = _canonical(code)
        if canonical != code:
            changes.append((row_id, canonical))
        if canonical is not None:
            by_code[canonical].append(row_id)

    duplicates = {code: ids for code, ids in by_code.items() if len(ids) > 1}
    if duplicates:
        listing = ", ".join(f"{code} (profiles {ids})" for code, ids in sorted(duplicates.items()))
        raise RuntimeError(
            "Cannot add unique Registration Code index; resolve duplicate codes first: " + listing
        )

    for row_id, canonical in changes:
        bind.execute(
            sa.text("UPDATE employee_profiles SET reg_code = :code WHERE id = :id"),
            {"code": canonical, "id": row_id},
        )

    if not _has_column("employee_profiles", "login_enabled"):
        op.add_column(
            "employee_profiles",
            sa.Column("login_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        )

    if not _has_index("employee_profiles", INDEX_NAME):
        op.create_index(
            INDEX_NAME,
            "employee_profiles",
            ["reg_code"],
            unique=True,
            sqlite_where=sa.text("reg_code IS NOT NULL"),
            mssql_where=sa.text("reg_code IS NOT NULL"),
        )


def downgrade() -> None:
    if _has_index("employee_profiles", INDEX_NAME):
        op.drop_index(INDEX_NAME, table_name="employee_profiles")
    if _has_column("employee_profiles", "login_enabled"):
        # SQL Server: the server default is a named constraint that must go before the column.
        if op.get_bind().dialect.name == "mssql":
            op.execute(
                "DECLARE @n sysname; "
                "SELECT @n = dc.name FROM sys.default_constraints dc "
                "JOIN sys.columns c ON c.default_object_id = dc.object_id "
                "WHERE dc.parent_object_id = OBJECT_ID('employee_profiles') AND c.name = 'login_enabled'; "
                "IF @n IS NOT NULL EXEC('ALTER TABLE employee_profiles DROP CONSTRAINT ' + @n);"
            )
        with op.batch_alter_table("employee_profiles") as batch:
            batch.drop_column("login_enabled")
