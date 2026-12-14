"""Monthly Tour Plan v2 ORM models (tables prefixed ``tp_``).

Dependency order (no circular foreign keys): monthly plan -> area request -> plan entry -> change request ->
history / visit rejection. ``employee_area_assignments`` is a standalone table these only read.

The old ``tour_programs`` / ``tour_plan_locks`` / ``standard_route_charts`` tables and ``route_deviations`` are
untouched; nothing here reads or writes them.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin, utc_now

PLAN_STATUSES = ("DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "RETURNED")
REQUEST_STATUSES = ("PENDING", "APPROVED", "REJECTED", "WITHDRAWN")
DAY_TYPES = ("WORKING", "WEEKLY_OFF", "HOLIDAY", "LEAVE", "MEETING")
MAX_AREAS_PER_DAY = 5
MAX_WORKING_WITH_PER_DAY = 5
REJECTION_REASONS = (
    "NO_APPROVED_PLAN",
    "NOT_WORKING_DAY",
    "CUSTOMER_AREA_MISSING",
    "TOUR_AREA_MISMATCH",
    "AREA_NOT_AUTHORISED",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class TpMonthlyPlan(Base, StandardAuditMixin):
    """One plan per employee (MR or Manager) per month. An MR's goes to their Manager, a Manager's to Admin."""

    __tablename__ = "tp_monthly_plans"
    __table_args__ = (
        CheckConstraint("plan_month BETWEEN 1 AND 12", name="CK_tpmp_month"),
        CheckConstraint("plan_year BETWEEN 2020 AND 2100", name="CK_tpmp_year"),
        CheckConstraint(_in("status", PLAN_STATUSES), name="CK_tpmp_status"),
        CheckConstraint(_in("owner_role", ("MR", "MANAGER")), name="CK_tpmp_owner_role"),
        CheckConstraint("owner_role <> 'MANAGER' OR reviewer_manager_id IS NULL", name="CK_tpmp_reviewer"),
        CheckConstraint(
            "owner_role <> 'MR' OR status = 'DRAFT' OR reviewer_manager_id IS NOT NULL", name="CK_tpmp_reviewer_set"
        ),
        CheckConstraint("reviewer_manager_id IS NULL OR reviewer_manager_id <> employee_id", name="CK_tpmp_not_self"),
        Index(
            "UX_tpmp_employee_month",
            "employee_id",
            "plan_year",
            "plan_month",
            unique=True,
            sqlite_where=text("is_deleted = 0"),
            mssql_where=text("is_deleted = 0"),
        ),
        Index("IX_tpmp_reviewer_status", "reviewer_manager_id", "status"),
        Index("IX_tpmp_owner_status", "owner_role", "status"),
        Index("IX_tpmp_month_status", "plan_year", "plan_month", "status"),
    )

    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    owner_role: Mapped[str] = mapped_column(String(20), nullable=False)
    reviewer_manager_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    plan_year: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_month: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    decision_remarks: Mapped[str | None] = mapped_column(String(500), nullable=True)
    submission_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Admin allowed this plan to be submitted after the submission cutoff (setting tour_plan.submission_cutoff_day)
    cutoff_override_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    cutoff_override_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cutoff_override_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)


class TpAreaRequest(Base, StandardAuditMixin):
    """An MR/Manager asking to work in an area that is not assigned to them. Decided by Admin only."""

    __tablename__ = "tp_area_requests"
    __table_args__ = (
        CheckConstraint(_in("status", REQUEST_STATUSES), name="CK_tpar_status"),
        CheckConstraint(
            "area_id IS NOT NULL OR (requested_area_name IS NOT NULL AND city_id IS NOT NULL)", name="CK_tpar_target"
        ),
        CheckConstraint(
            "status IN ('PENDING','WITHDRAWN') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="CK_tpar_decided",
        ),
        Index(
            "UX_tpar_open_date",
            "plan_id",
            "planned_date",
            unique=True,
            sqlite_where=text("status = 'PENDING'"),
            mssql_where=text("status = 'PENDING'"),
        ),
        Index("UX_tpar_assignment", "resolved_assignment_id", unique=True,
              sqlite_where=text("resolved_assignment_id IS NOT NULL"),
              mssql_where=text("resolved_assignment_id IS NOT NULL")),
        Index("IX_tpar_status", "status", "created_at"),
    )

    plan_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_monthly_plans.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    manager_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True, index=True)
    planned_date: Mapped[date] = mapped_column(Date, nullable=False)
    state_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("states.id"), nullable=False)
    district_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("districts.id"), nullable=True)
    city_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cities.id"), nullable=True)
    area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=True)
    requested_area_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_remarks: Mapped[str | None] = mapped_column(String(500), nullable=True)
    resolved_assignment_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("employee_area_assignments.id"), nullable=True
    )


class TpPlanEntry(Base, StandardAuditMixin):
    """One date of a monthly plan: the working area (assigned or requested) and an optional Working With."""

    __tablename__ = "tp_plan_entries"
    __table_args__ = (
        CheckConstraint(_in("day_type", DAY_TYPES), name="CK_tpe_day_type"),
        CheckConstraint(
            "(day_type = 'WORKING' AND ((area_id IS NOT NULL AND area_request_id IS NULL)"
            " OR (area_id IS NULL AND area_request_id IS NOT NULL)))"
            " OR (day_type <> 'WORKING' AND area_id IS NULL AND area_request_id IS NULL"
            " AND working_with_user_id IS NULL)",
            name="CK_tpe_area_source",
        ),
        Index("UX_tpe_plan_date", "plan_id", "work_date", unique=True),
        Index("IX_tpe_area", "area_id"),
    )

    plan_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_monthly_plans.id"), nullable=False)
    work_date: Mapped[date] = mapped_column(Date, nullable=False)
    day_type: Mapped[str] = mapped_column(String(20), nullable=False, default="WORKING")
    area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=True)
    area_request_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tp_area_requests.id"), nullable=True)
    working_with_user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TpEntryArea(Base, StandardAuditMixin):
    """Every area of a working day (several per day). The first one is also kept on ``tp_plan_entries``
    (``area_id`` / ``area_request_id``) so older clients, reports and checks still see the day's main area."""

    __tablename__ = "tp_entry_areas"
    __table_args__ = (
        CheckConstraint(
            "(area_id IS NOT NULL AND area_request_id IS NULL) OR (area_id IS NULL AND area_request_id IS NOT NULL)",
            name="CK_tpea_one_source",
        ),
        Index("UX_tpea_entry_area", "entry_id", "area_id", unique=True,
              sqlite_where=text("area_id IS NOT NULL"), mssql_where=text("area_id IS NOT NULL")),
        Index("UX_tpea_entry_request", "entry_id", "area_request_id", unique=True,
              sqlite_where=text("area_request_id IS NOT NULL"), mssql_where=text("area_request_id IS NOT NULL")),
        Index("IX_tpea_area", "area_id"),
    )

    entry_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_plan_entries.id"), nullable=False, index=True)
    area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=True)
    area_request_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tp_area_requests.id"), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class TpEntryWorkingWith(Base, StandardAuditMixin):
    """Every Working With person of a working day (several per day); the first is also on the entry."""

    __tablename__ = "tp_entry_working_with"
    __table_args__ = (Index("UX_tpew_entry_user", "entry_id", "user_id", unique=True),)

    entry_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_plan_entries.id"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class TpChangeRequest(Base, StandardAuditMixin):
    """Emergency change of an APPROVED day's area. Only Admin decides."""

    __tablename__ = "tp_change_requests"
    __table_args__ = (
        CheckConstraint(_in("status", REQUEST_STATUSES), name="CK_tpcr_status"),
        CheckConstraint("from_area_id IS NULL OR from_area_id <> to_area_id", name="CK_tpcr_differs"),
        CheckConstraint(
            "status IN ('PENDING','WITHDRAWN') OR (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="CK_tpcr_decided",
        ),
        Index(
            "UX_tpcr_open_entry",
            "entry_id",
            unique=True,
            sqlite_where=text("status = 'PENDING'"),
            mssql_where=text("status = 'PENDING'"),
        ),
        Index("IX_tpcr_status", "status", "created_at"),
    )

    entry_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_plan_entries.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    from_area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=True)
    to_area_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=False)
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    decided_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_remarks: Mapped[str | None] = mapped_column(String(500), nullable=True)


class TpHistory(Base, StandardAuditMixin):
    """Append-only timeline of every important action on a plan, its area requests and its change requests."""

    __tablename__ = "tp_history"
    __table_args__ = (Index("IX_tph_plan_time", "plan_id", "occurred_at"),)

    plan_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tp_monthly_plans.id"), nullable=False)
    entry_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tp_plan_entries.id"), nullable=True)
    area_request_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tp_area_requests.id"), nullable=True)
    change_request_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tp_change_requests.id"), nullable=True
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    actor_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    remarks: Mapped[str | None] = mapped_column(String(500), nullable=True)
    detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class TpVisitRejection(Base, StandardAuditMixin):
    """A visit refused by Tour Plan enforcement (also the Admin data-quality list for customers without an area)."""

    __tablename__ = "tp_visit_rejections"
    __table_args__ = (
        CheckConstraint(_in("reason_code", REJECTION_REASONS), name="CK_tpvr_reason"),
        Index("IX_tpvr_employee_date", "employee_id", "activity_date"),
        Index("IX_tpvr_reason", "reason_code", "occurred_at"),
    )

    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    activity_date: Mapped[date] = mapped_column(Date, nullable=False)
    customer_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    doctor_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("doctors.id"), nullable=True)
    chemist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("chemists.id"), nullable=True)
    stockist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("stockists.id"), nullable=True)
    plan_entry_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("tp_plan_entries.id"), nullable=True)
    reason_code: Mapped[str] = mapped_column(String(40), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
