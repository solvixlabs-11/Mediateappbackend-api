"""tour_plan_v2

Revision ID: v6d7e8f9a0b1
Revises: u5c6d7e8f9a0
Create Date: 2026-12-13 18:30:00.000000

PREPARED, NOT YET APPLIED to any database (waiting for owner approval; test on a scratch SQL Server first).

Adds the monthly Tour Plan v2 tables. Purely additive: the old ``tour_programs``, ``tour_plan_locks``,
``standard_route_charts``, ``route_deviations`` and approval rows are not touched or read.

Creation order (no circular foreign keys):
  tp_monthly_plans -> tp_area_requests -> tp_plan_entries -> tp_change_requests -> tp_history, tp_visit_rejections
``tp_area_requests.resolved_assignment_id`` points at ``employee_area_assignments`` (previous revision).

* one plan per employee per month (filtered unique index); an MR's plan is reviewed by a Manager, a Manager's by
  Admin (CHECK constraints keep owner_role / reviewer / status consistent);
* one row per date (unique), a working day has exactly ONE of an assigned area or an area request (CHECK);
* one pending new-area request per plan and date, one pending change request per entry (filtered unique indexes);
* tp_history is append-only by convention (the application never updates or deletes it).

Re-running upgrade is safe (each table is created only if missing). Downgrade drops these tables in reverse order
and refuses to run while any of them holds rows, so no Tour Plan history is lost silently.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "v6d7e8f9a0b1"
down_revision: str | Sequence[str] | None = "u5c6d7e8f9a0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES_IN_CREATE_ORDER = (
    "tp_monthly_plans",
    "tp_area_requests",
    "tp_plan_entries",
    "tp_change_requests",
    "tp_history",
    "tp_visit_rejections",
)

PLAN_STATUSES = "'DRAFT','SUBMITTED','APPROVED','REJECTED'"
REQUEST_STATUSES = "'PENDING','APPROVED','REJECTED','WITHDRAWN'"
REJECTION_REASONS = (
    "'NO_APPROVED_PLAN','NOT_WORKING_DAY','CUSTOMER_AREA_MISSING','TOUR_AREA_MISMATCH','AREA_NOT_AUTHORISED'"
)


def _where(condition: str) -> dict[str, sa.TextClause]:
    return {"sqlite_where": sa.text(condition), "mssql_where": sa.text(condition)}


def _fk(target: str) -> sa.ForeignKey:
    return sa.ForeignKey(target)


def _audit() -> list[sa.Column]:
    return [
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("client_uuid", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("row_version", sa.Integer(), nullable=False, server_default="1"),
    ]


def _uuid_index(table: str) -> None:
    op.create_index(f"ix_{table}_client_uuid", table, ["client_uuid"], unique=True, **_where("client_uuid IS NOT NULL"))


def _missing(name: str) -> bool:
    bind = op.get_bind()
    return op.get_context().as_sql or name not in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    if _missing("tp_monthly_plans"):
        op.create_table(
            "tp_monthly_plans", *_audit(),
            sa.Column("employee_id", sa.BigInteger(), _fk("users.id"), nullable=False),
            sa.Column("owner_role", sa.String(20), nullable=False),
            sa.Column("reviewer_manager_id", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("plan_year", sa.Integer(), nullable=False),
            sa.Column("plan_month", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decided_by", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("decision_remarks", sa.String(500), nullable=True),
            sa.Column("submission_count", sa.Integer(), nullable=False, server_default="0"),
            sa.CheckConstraint("plan_month BETWEEN 1 AND 12", name="CK_tpmp_month"),
            sa.CheckConstraint("plan_year BETWEEN 2020 AND 2100", name="CK_tpmp_year"),
            sa.CheckConstraint(f"status IN ({PLAN_STATUSES})", name="CK_tpmp_status"),
            sa.CheckConstraint("owner_role IN ('MR','MANAGER')", name="CK_tpmp_owner_role"),
            sa.CheckConstraint("owner_role <> 'MANAGER' OR reviewer_manager_id IS NULL", name="CK_tpmp_reviewer"),
            sa.CheckConstraint(
                "owner_role <> 'MR' OR status = 'DRAFT' OR reviewer_manager_id IS NOT NULL", name="CK_tpmp_reviewer_set"
            ),
            sa.CheckConstraint("reviewer_manager_id IS NULL OR reviewer_manager_id <> employee_id", name="CK_tpmp_not_self"),
        )
        _uuid_index("tp_monthly_plans")
        op.create_index("ix_tp_monthly_plans_employee_id", "tp_monthly_plans", ["employee_id"])
        op.create_index("UX_tpmp_employee_month", "tp_monthly_plans", ["employee_id", "plan_year", "plan_month"],
                        unique=True, **_where("is_deleted = 0"))
        op.create_index("IX_tpmp_reviewer_status", "tp_monthly_plans", ["reviewer_manager_id", "status"])
        op.create_index("IX_tpmp_owner_status", "tp_monthly_plans", ["owner_role", "status"])
        op.create_index("IX_tpmp_month_status", "tp_monthly_plans", ["plan_year", "plan_month", "status"])

    if _missing("tp_area_requests"):
        op.create_table(
            "tp_area_requests", *_audit(),
            sa.Column("plan_id", sa.BigInteger(), _fk("tp_monthly_plans.id"), nullable=False),
            sa.Column("employee_id", sa.BigInteger(), _fk("users.id"), nullable=False),
            sa.Column("manager_id", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("planned_date", sa.Date(), nullable=False),
            sa.Column("state_id", sa.BigInteger(), _fk("states.id"), nullable=False),
            sa.Column("district_id", sa.BigInteger(), _fk("districts.id"), nullable=True),
            sa.Column("city_id", sa.BigInteger(), _fk("cities.id"), nullable=True),
            sa.Column("area_id", sa.BigInteger(), _fk("areas.id"), nullable=True),
            sa.Column("requested_area_name", sa.String(100), nullable=True),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("decided_by", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision_remarks", sa.String(500), nullable=True),
            sa.Column("resolved_assignment_id", sa.BigInteger(), _fk("employee_area_assignments.id"), nullable=True),
            sa.CheckConstraint(f"status IN ({REQUEST_STATUSES})", name="CK_tpar_status"),
            sa.CheckConstraint(
                "area_id IS NOT NULL OR (requested_area_name IS NOT NULL AND city_id IS NOT NULL)", name="CK_tpar_target"
            ),
            sa.CheckConstraint(
                "status IN ('PENDING','WITHDRAWN') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
                name="CK_tpar_decided",
            ),
        )
        _uuid_index("tp_area_requests")
        op.create_index("ix_tp_area_requests_plan_id", "tp_area_requests", ["plan_id"])
        op.create_index("ix_tp_area_requests_employee_id", "tp_area_requests", ["employee_id"])
        op.create_index("ix_tp_area_requests_manager_id", "tp_area_requests", ["manager_id"])
        op.create_index("UX_tpar_open_date", "tp_area_requests", ["plan_id", "planned_date"], unique=True,
                        **_where("status = 'PENDING'"))
        op.create_index("UX_tpar_assignment", "tp_area_requests", ["resolved_assignment_id"], unique=True,
                        **_where("resolved_assignment_id IS NOT NULL"))
        op.create_index("IX_tpar_status", "tp_area_requests", ["status", "created_at"])

    if _missing("tp_plan_entries"):
        op.create_table(
            "tp_plan_entries", *_audit(),
            sa.Column("plan_id", sa.BigInteger(), _fk("tp_monthly_plans.id"), nullable=False),
            sa.Column("work_date", sa.Date(), nullable=False),
            sa.Column("day_type", sa.String(20), nullable=False),
            sa.Column("area_id", sa.BigInteger(), _fk("areas.id"), nullable=True),
            sa.Column("area_request_id", sa.BigInteger(), _fk("tp_area_requests.id"), nullable=True),
            sa.Column("working_with_user_id", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("remarks", sa.String(255), nullable=True),
            sa.CheckConstraint("day_type IN ('WORKING','WEEKLY_OFF','HOLIDAY')", name="CK_tpe_day_type"),
            sa.CheckConstraint(
                "(day_type = 'WORKING' AND ((area_id IS NOT NULL AND area_request_id IS NULL)"
                " OR (area_id IS NULL AND area_request_id IS NOT NULL)))"
                " OR (day_type <> 'WORKING' AND area_id IS NULL AND area_request_id IS NULL"
                " AND working_with_user_id IS NULL)",
                name="CK_tpe_area_source",
            ),
        )
        _uuid_index("tp_plan_entries")
        op.create_index("UX_tpe_plan_date", "tp_plan_entries", ["plan_id", "work_date"], unique=True)
        op.create_index("IX_tpe_area", "tp_plan_entries", ["area_id"])

    if _missing("tp_change_requests"):
        op.create_table(
            "tp_change_requests", *_audit(),
            sa.Column("entry_id", sa.BigInteger(), _fk("tp_plan_entries.id"), nullable=False),
            sa.Column("employee_id", sa.BigInteger(), _fk("users.id"), nullable=False),
            sa.Column("from_area_id", sa.BigInteger(), _fk("areas.id"), nullable=True),
            sa.Column("to_area_id", sa.BigInteger(), _fk("areas.id"), nullable=False),
            sa.Column("reason", sa.String(500), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("decided_by", sa.BigInteger(), _fk("users.id"), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decision_remarks", sa.String(500), nullable=True),
            sa.CheckConstraint(f"status IN ({REQUEST_STATUSES})", name="CK_tpcr_status"),
            sa.CheckConstraint("from_area_id IS NULL OR from_area_id <> to_area_id", name="CK_tpcr_differs"),
            sa.CheckConstraint(
                "status IN ('PENDING','WITHDRAWN') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
                name="CK_tpcr_decided",
            ),
        )
        _uuid_index("tp_change_requests")
        op.create_index("ix_tp_change_requests_entry_id", "tp_change_requests", ["entry_id"])
        op.create_index("ix_tp_change_requests_employee_id", "tp_change_requests", ["employee_id"])
        op.create_index("UX_tpcr_open_entry", "tp_change_requests", ["entry_id"], unique=True,
                        **_where("status = 'PENDING'"))
        op.create_index("IX_tpcr_status", "tp_change_requests", ["status", "created_at"])

    if _missing("tp_history"):
        op.create_table(
            "tp_history", *_audit(),
            sa.Column("plan_id", sa.BigInteger(), _fk("tp_monthly_plans.id"), nullable=False),
            sa.Column("entry_id", sa.BigInteger(), _fk("tp_plan_entries.id"), nullable=True),
            sa.Column("area_request_id", sa.BigInteger(), _fk("tp_area_requests.id"), nullable=True),
            sa.Column("change_request_id", sa.BigInteger(), _fk("tp_change_requests.id"), nullable=True),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("from_status", sa.String(20), nullable=True),
            sa.Column("to_status", sa.String(20), nullable=True),
            sa.Column("actor_id", sa.BigInteger(), _fk("users.id"), nullable=False),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("remarks", sa.String(500), nullable=True),
            sa.Column("detail_json", sa.Text(), nullable=True),
        )
        _uuid_index("tp_history")
        op.create_index("IX_tph_plan_time", "tp_history", ["plan_id", "occurred_at"])

    if _missing("tp_visit_rejections"):
        op.create_table(
            "tp_visit_rejections", *_audit(),
            sa.Column("employee_id", sa.BigInteger(), _fk("users.id"), nullable=False),
            sa.Column("activity_date", sa.Date(), nullable=False),
            sa.Column("customer_type", sa.String(20), nullable=True),
            sa.Column("doctor_id", sa.BigInteger(), _fk("doctors.id"), nullable=True),
            sa.Column("chemist_id", sa.BigInteger(), _fk("chemists.id"), nullable=True),
            sa.Column("stockist_id", sa.BigInteger(), _fk("stockists.id"), nullable=True),
            sa.Column("plan_entry_id", sa.BigInteger(), _fk("tp_plan_entries.id"), nullable=True),
            sa.Column("reason_code", sa.String(40), nullable=False),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(f"reason_code IN ({REJECTION_REASONS})", name="CK_tpvr_reason"),
        )
        _uuid_index("tp_visit_rejections")
        op.create_index("IX_tpvr_employee_date", "tp_visit_rejections", ["employee_id", "activity_date"])
        op.create_index("IX_tpvr_reason", "tp_visit_rejections", ["reason_code", "occurred_at"])


def downgrade() -> None:
    bind = op.get_bind()
    offline = op.get_context().as_sql
    present = set() if offline else set(sa.inspect(bind).get_table_names())
    if not offline:
        holding = [t for t in TABLES_IN_CREATE_ORDER if t in present
                   and bind.execute(sa.text(f"SELECT COUNT(*) FROM {t}")).scalar()]
        if holding:
            raise RuntimeError(
                "Tour Plan history exists in: " + ", ".join(holding) + ". Refusing to drop it. Export or archive "
                "these tables first; nothing is deleted by this migration while they hold rows."
            )
    for table in reversed(TABLES_IN_CREATE_ORDER):
        if offline or table in present:
            op.drop_table(table)
