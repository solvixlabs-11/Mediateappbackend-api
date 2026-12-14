"""tour_plan_phase2

Revision ID: y9a0b1c2d3e4
Revises: x8f9a0b1c2d3
Create Date: 2026-12-15 09:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner approves.

Monthly Tour Plan Phase 2 (owner decisions D1-D4, 2026-12-14):

1. ``holidays``: a dated Holiday Master (national or per state). Old ``master_items`` rows of type HOLIDAY (date
   only inside the code / name) are COPIED here once, when the new table is empty; the old rows are not changed.
2. ``tp_entry_areas`` / ``tp_entry_working_with``: several areas and several Working With people per plan day.
   Every existing day's area / area request / Working With is copied in as its first row.
3. ``tp_plan_entries``: day types LEAVE and MEETING added (CHECK constraint widened).
4. ``tp_monthly_plans``: ``cutoff_override_by`` / ``_at`` / ``_reason`` (Admin lets a plan be submitted late).
5. ``route_deviations.plan_entry_id`` and ``dcr_visits.deviation_id``: deviations tied to plan days and visits.

Additive: nothing is dropped or renamed and no existing value changes. Foreign keys have no ON DELETE action
(SQL Server rejects multiple cascade paths); the application clears links before it deletes a plan date.
Every step checks first, so a re-run is safe. Downgrade removes what this revision added (the copied data too).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date

import sqlalchemy as sa
from alembic import op

revision: str = "y9a0b1c2d3e4"
down_revision: str | Sequence[str] | None = "x8f9a0b1c2d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_DAY_TYPES = "'WORKING', 'WEEKLY_OFF', 'HOLIDAY'"
NEW_DAY_TYPES = "'WORKING', 'WEEKLY_OFF', 'HOLIDAY', 'LEAVE', 'MEETING'"
HOLIDAY_TYPES = "'NATIONAL', 'GAZETTED', 'STATE', 'COMPANY', 'OPTIONAL'"


def _insp() -> sa.engine.reflection.Inspector:
    return sa.inspect(op.get_bind())


def _sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _has_table(name: str) -> bool:
    return _insp().has_table(name)


def _columns(table: str) -> set[str]:
    return {c["name"] for c in _insp().get_columns(table)}


def _has_fk(table: str, column: str, referred: str) -> bool:
    return any(fk["constrained_columns"] == [column] and fk["referred_table"] == referred
               for fk in _insp().get_foreign_keys(table))


def _has_index(table: str, name: str) -> bool:
    return any(ix["name"] == name for ix in _insp().get_indexes(table))


# Unique client_uuid indexes are filtered (WHERE client_uuid IS NOT NULL): SQL Server lets a plain unique index hold
# only one NULL, and rows copied by this migration carry no client_uuid.
def _audit_columns() -> list[sa.Column]:
    """The StandardAuditMixin columns, as every table of this schema has them."""
    return [
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("client_uuid", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
    ]


def _add_columns_with_fks(table: str, columns: list[sa.Column], fks: list[tuple[str, str, str]],
                          indexes: list[tuple[str, str]]) -> None:
    present = _columns(table)
    missing = [c for c in columns if c.name not in present]
    new_fks = [fk for fk in fks if not _has_fk(table, fk[1], fk[2])]
    if _sqlite():
        if missing or new_fks:
            with op.batch_alter_table(table) as batch:
                for col in missing:
                    batch.add_column(col)
                for name, column, referred in new_fks:
                    batch.create_foreign_key(name, referred, [column], ["id"])
    else:
        for col in missing:
            op.add_column(table, col)
        for name, column, referred in new_fks:
            op.create_foreign_key(name, table, referred, [column], ["id"])
    for name, column in indexes:
        if not _has_index(table, name):
            op.create_index(name, table, [column], unique=False)


def _swap_day_types(values: str) -> None:
    if _sqlite():
        with op.batch_alter_table("tp_plan_entries") as batch:
            batch.drop_constraint("CK_tpe_day_type", type_="check")
            batch.create_check_constraint("CK_tpe_day_type", f"day_type IN ({values})")
    else:
        op.execute("ALTER TABLE tp_plan_entries DROP CONSTRAINT CK_tpe_day_type")
        op.execute(f"ALTER TABLE tp_plan_entries ADD CONSTRAINT CK_tpe_day_type CHECK (day_type IN ({values}))")


# ----------------------------------------------------------------------------------------------- holidays
def _create_holidays() -> None:
    if _has_table("holidays"):
        return
    op.create_table(
        "holidays",
        *_audit_columns(),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("holiday_type", sa.String(length=20), nullable=False, server_default="NATIONAL"),
        sa.Column("state_id", sa.BigInteger(), sa.ForeignKey("states.id", name="fk_holidays_state_id"), nullable=True),
        sa.Column("remarks", sa.String(length=255), nullable=True),
        sa.CheckConstraint(f"holiday_type IN ({HOLIDAY_TYPES})", name="CK_holidays_type"),
    )
    op.create_index("ix_holidays_client_uuid", "holidays", ["client_uuid"], unique=True,
                    mssql_where=sa.text("client_uuid IS NOT NULL"), sqlite_where=sa.text("client_uuid IS NOT NULL"))
    op.create_index("IX_holidays_date_state", "holidays", ["holiday_date", "state_id"])


_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _holiday_type(text: str) -> str:
    low = text.lower()
    for word, kind in (("national", "NATIONAL"), ("gazetted", "GAZETTED"), ("state", "STATE"),
                       ("optional", "OPTIONAL")):
        if word in low:
            return kind
    return "COMPANY"


def _copy_old_holidays() -> None:
    """Copy master_items HOLIDAY rows that carry a date (``HOL-YYYY-MM-DD`` / ``YYYY-MM-DD: Name``) once."""
    bind = op.get_bind()
    if not _has_table("master_items") or bind.execute(sa.text("SELECT COUNT(*) FROM holidays")).scalar():
        return
    states = {str(n).strip().lower(): i for i, n in bind.execute(sa.text("SELECT id, name FROM states"))}
    rows = bind.execute(sa.text(
        "SELECT code, name, description, is_active FROM master_items WHERE type = 'HOLIDAY' AND is_deleted = :no"
    ), {"no": False}).all()
    seen: set[tuple[date, int | None, str]] = set()
    for code, name, description, is_active in rows:
        found = _DATE.search(code or "") or _DATE.search(name or "")
        if not found:
            continue  # no date anywhere: nothing safe to copy
        try:
            day = date(int(found[1]), int(found[2]), int(found[3]))
        except ValueError:
            continue
        label = re.sub(r"^\s*\d{4}-\d{2}-\d{2}\s*:?\s*", "", name or "").strip() or (name or "Holiday").strip()
        desc = (description or "").strip()
        state_id = states.get(desc.lower())
        kind = "STATE" if state_id else _holiday_type(desc)
        key = (day, state_id, label.lower())
        if key in seen:
            continue
        seen.add(key)
        bind.execute(sa.text(
            "INSERT INTO holidays (holiday_date, name, holiday_type, state_id, remarks, is_active, is_deleted, "
            "row_version, created_at, updated_at) VALUES (:d, :n, :t, :s, :r, :a, :no, 1, CURRENT_TIMESTAMP, "
            "CURRENT_TIMESTAMP)"
        ), {"d": day, "n": label[:100], "t": kind, "s": state_id, "r": (
            f"Copied from master item {code}"
            + ("; state not recorded in the old master - choose the state" if kind == "STATE" and not state_id else "")
        )[:255], "a": bool(is_active), "no": False})


# ----------------------------------------------------------------------------------------------- plan days
def _create_entry_children() -> None:
    if not _has_table("tp_entry_areas"):
        op.create_table(
            "tp_entry_areas",
            *_audit_columns(),
            sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("tp_plan_entries.id", name="fk_tpea_entry_id"),
                      nullable=False),
            sa.Column("area_id", sa.BigInteger(), sa.ForeignKey("areas.id", name="fk_tpea_area_id"), nullable=True),
            sa.Column("area_request_id", sa.BigInteger(),
                      sa.ForeignKey("tp_area_requests.id", name="fk_tpea_area_request_id"), nullable=True),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.CheckConstraint(
                "(area_id IS NOT NULL AND area_request_id IS NULL) OR "
                "(area_id IS NULL AND area_request_id IS NOT NULL)", name="CK_tpea_one_source"),
        )
        op.create_index("ix_tp_entry_areas_client_uuid", "tp_entry_areas", ["client_uuid"], unique=True,
                        mssql_where=sa.text("client_uuid IS NOT NULL"), sqlite_where=sa.text("client_uuid IS NOT NULL"))
        op.create_index("ix_tp_entry_areas_entry_id", "tp_entry_areas", ["entry_id"])
        op.create_index("IX_tpea_area", "tp_entry_areas", ["area_id"])
        op.create_index("UX_tpea_entry_area", "tp_entry_areas", ["entry_id", "area_id"], unique=True,
                        sqlite_where=sa.text("area_id IS NOT NULL"), mssql_where=sa.text("area_id IS NOT NULL"))
        op.create_index("UX_tpea_entry_request", "tp_entry_areas", ["entry_id", "area_request_id"], unique=True,
                        sqlite_where=sa.text("area_request_id IS NOT NULL"),
                        mssql_where=sa.text("area_request_id IS NOT NULL"))
    if not _has_table("tp_entry_working_with"):
        op.create_table(
            "tp_entry_working_with",
            *_audit_columns(),
            sa.Column("entry_id", sa.BigInteger(), sa.ForeignKey("tp_plan_entries.id", name="fk_tpew_entry_id"),
                      nullable=False),
            sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", name="fk_tpew_user_id"), nullable=False),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        )
        op.create_index("ix_tp_entry_working_with_client_uuid", "tp_entry_working_with", ["client_uuid"], unique=True,
                        mssql_where=sa.text("client_uuid IS NOT NULL"), sqlite_where=sa.text("client_uuid IS NOT NULL"))
        op.create_index("ix_tp_entry_working_with_entry_id", "tp_entry_working_with", ["entry_id"])
        op.create_index("UX_tpew_entry_user", "tp_entry_working_with", ["entry_id", "user_id"], unique=True)


def _copy_existing_days() -> None:
    """Each existing day's single area / request / Working With becomes its first child row (once)."""
    op.execute(
        "INSERT INTO tp_entry_areas (entry_id, area_id, area_request_id, sort_order, is_active, is_deleted, "
        "row_version, created_at, updated_at, created_by) "
        "SELECT e.id, e.area_id, CASE WHEN e.area_id IS NULL THEN e.area_request_id END, 0, 1, 0, 1, "
        "CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, e.created_by FROM tp_plan_entries e "
        "WHERE (e.area_id IS NOT NULL OR e.area_request_id IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM tp_entry_areas a WHERE a.entry_id = e.id)"
    )
    op.execute(
        "INSERT INTO tp_entry_working_with (entry_id, user_id, sort_order, is_active, is_deleted, row_version, "
        "created_at, updated_at, created_by) "
        "SELECT e.id, e.working_with_user_id, 0, 1, 0, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, e.created_by "
        "FROM tp_plan_entries e WHERE e.working_with_user_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM tp_entry_working_with w WHERE w.entry_id = e.id)"
    )


def upgrade() -> None:
    _create_holidays()
    _copy_old_holidays()
    _create_entry_children()
    _copy_existing_days()
    _swap_day_types(NEW_DAY_TYPES)
    _add_columns_with_fks(
        "tp_monthly_plans",
        [sa.Column("cutoff_override_by", sa.BigInteger(), nullable=True),
         sa.Column("cutoff_override_at", sa.DateTime(timezone=True), nullable=True),
         sa.Column("cutoff_override_reason", sa.String(length=500), nullable=True)],
        [("fk_tpmp_cutoff_override_by", "cutoff_override_by", "users")],
        [],
    )
    _add_columns_with_fks(
        "route_deviations",
        [sa.Column("plan_entry_id", sa.BigInteger(), nullable=True)],
        [("fk_route_deviations_plan_entry_id", "plan_entry_id", "tp_plan_entries")],
        [("ix_route_deviations_plan_entry_id", "plan_entry_id")],
    )
    _add_columns_with_fks(
        "dcr_visits",
        [sa.Column("deviation_id", sa.BigInteger(), nullable=True)],
        [("fk_dcr_visits_deviation_id", "deviation_id", "route_deviations")],
        [("ix_dcr_visits_deviation_id", "deviation_id")],
    )


def _drop_columns(table: str, columns: list[str], fks: list[tuple[str, str, str]], indexes: list[str]) -> None:
    for name in indexes:
        if _has_index(table, name):
            op.drop_index(name, table_name=table)
    present = _columns(table)
    if _sqlite():
        with op.batch_alter_table(table) as batch:
            for name, column, referred in fks:
                if _has_fk(table, column, referred):
                    batch.drop_constraint(name, type_="foreignkey")
            for col in columns:
                if col in present:
                    batch.drop_column(col)
    else:
        for name, column, referred in fks:
            if _has_fk(table, column, referred):
                op.drop_constraint(name, table, type_="foreignkey")
        for col in columns:
            if col in present:
                op.drop_column(table, col)


def downgrade() -> None:
    _drop_columns("dcr_visits", ["deviation_id"], [("fk_dcr_visits_deviation_id", "deviation_id", "route_deviations")],
                  ["ix_dcr_visits_deviation_id"])
    _drop_columns("route_deviations", ["plan_entry_id"],
                  [("fk_route_deviations_plan_entry_id", "plan_entry_id", "tp_plan_entries")],
                  ["ix_route_deviations_plan_entry_id"])
    _drop_columns("tp_monthly_plans", ["cutoff_override_by", "cutoff_override_at", "cutoff_override_reason"],
                  [("fk_tpmp_cutoff_override_by", "cutoff_override_by", "users")], [])
    # days typed LEAVE / MEETING become HOLIDAY (the closest older non-working type) so the old constraint holds
    op.execute("UPDATE tp_plan_entries SET day_type = 'HOLIDAY' WHERE day_type IN ('LEAVE', 'MEETING')")
    _swap_day_types(OLD_DAY_TYPES)
    for table in ("tp_entry_working_with", "tp_entry_areas", "holidays"):
        if _has_table(table):
            op.drop_table(table)
