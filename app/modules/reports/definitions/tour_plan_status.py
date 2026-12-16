"""Tour Plan Status Report: who has entered, submitted and had approved their Monthly Tour Plan (v2).

Reads ``tp_monthly_plans`` / ``tp_plan_entries`` only. The old ``tour_programs`` table is not used any more.
One row per MR / Manager in scope for the selected month. The month comes from ``month`` plus either ``year``
(calendar year) or ``financial_year`` (Indian FY code such as ``2627`` = April 2026 to March 2027).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import Area, City, Designation
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.tourplan.models import TpMonthlyPlan, TpPlanEntry
from app.modules.users.models import ManagerMRAssignment, Role, User

PLAN_OWNER_ROLES = ("MR", "MANAGER")
STATUS_LABELS = {
    None: "Not Entered",
    "DRAFT": "Not Submitted",
    "SUBMITTED": "Pending Approval",
    "APPROVED": "Approved",
    "REJECTED": "Rejected",
    "RETURNED": "Returned for Correction",
}
MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER",
          "NOVEMBER", "DECEMBER"]


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail, headers={"X-Error-Code": "INVALID_FILTER"})


def parse_month(value: Any) -> int:
    """Month as 1-12, a numeric string, or a month name."""
    text = str(value or "").strip().upper()
    if text.isdigit() and 1 <= int(text) <= 12:
        return int(text)
    for i, name in enumerate(MONTHS, start=1):
        if text in (name, name[:3]):
            return i
    raise _bad("Filter 'Month' must be a month (1-12 or a month name)")


def resolve_plan_month(filters: dict[str, Any]) -> tuple[int, int]:
    """(year, month) of the plan from ``month`` + ``year`` or ``month`` + ``financial_year``."""
    month = parse_month(filters.get("month"))
    year = filters.get("year")
    if year not in (None, ""):
        try:
            return int(year), month
        except (TypeError, ValueError) as err:
            raise _bad("Filter 'Year' must be a year such as 2026") from err
    digits = re.sub(r"\D", "", str(filters.get("financial_year") or ""))
    if len(digits) == 4 and digits[:2] != "20":  # FY code: "2627" -> starts April 2026
        start = 2000 + int(digits[:2])
    elif len(digits) >= 4:  # "2026-27" / "2026-2027" -> starts April 2026
        start = int(digits[:4])
    else:
        raise _bad("Filter 'Financial Year' is required (for example 2627)")
    return (start if month >= 4 else start + 1), month


def _id_list(value: Any) -> list[str]:
    if value in (None, "", []):
        return []
    items = value if isinstance(value, list) else [value]
    return [str(v).strip() for v in items if str(v).strip()]


class TourPlanStatusReport(BaseReport):
    key = "tour_plan_status"
    extra_filters = frozenset({'designations', 'filter', 'states'})
    title = "Tour Plan Status Report"
    group = "Plans & HR"
    description = "Monthly Tour Plan status per MR / Manager: not entered, not submitted, pending, approved."
    landscape = True
    footer = "Counts APPROVED, SUBMITTED, DRAFT, RETURNED and REJECTED Monthly Tour Plans for the month; employees with no plan show as Not Entered. Inactive employees only with Filter = All or Inactive."
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Reg. Code", type="string", align="center"),
            ReportColumn(key="role", label="Role", type="string", align="center"),
            ReportColumn(key="designation", label="Designation", type="string"),
            ReportColumn(key="manager", label="Manager", type="string"),
            ReportColumn(key="plan_status", label="Tour Plan Status", type="status", align="center"),
            ReportColumn(key="working_days", label="Working Days", type="number", align="right"),
            ReportColumn(key="planned_days", label="Dates Planned", type="number", align="right"),
            ReportColumn(key="submitted_at", label="Submitted On", type="string", align="center"),
            ReportColumn(key="decided_by", label="Decided By", type="string"),
            ReportColumn(key="decided_at", label="Decided On", type="string", align="center"),
            ReportColumn(key="remarks", label="Decision Remarks", type="string"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        if not isinstance(filters, dict):  # the older /reports/{key} endpoint passes a Pydantic object
            filters = filters.model_dump() if hasattr(filters, "model_dump") else dict(vars(filters))
        year, month = resolve_plan_month(filters)

        users_q = (
            db.query(User).join(Role, Role.id == User.role_id)
            .filter(Role.code.in_(PLAN_OWNER_ROLES), User.is_deleted == False)  # noqa: E712
        )
        status_filter = str(filters.get("filter") or "ACTIVE").upper()
        if status_filter == "ACTIVE":
            users_q = users_q.filter(User.is_active == True)  # noqa: E712
        elif status_filter == "INACTIVE":
            users_q = users_q.filter(User.is_active == False)  # noqa: E712
        if user_ids is not None:
            users_q = users_q.filter(User.id.in_(user_ids or [0]))

        state_ids = [int(s) for s in _id_list(filters.get("states")) if s.isdigit()]
        if state_ids:  # an employee belongs to a state through a currently assigned working area there
            in_state = (
                db.query(EmployeeAreaAssignment.employee_id)
                .join(Area, Area.id == EmployeeAreaAssignment.area_id)
                .join(City, City.id == Area.city_id)
                .filter(EmployeeAreaAssignment.is_active == True, City.state_id.in_(state_ids))  # noqa: E712
            )
            users_q = users_q.filter(User.id.in_(in_state))

        designation_of = self._designations(db)
        wanted_designations = {d.upper() for d in _id_list(filters.get("designations"))}

        users = users_q.order_by(User.full_name.asc()).all()
        ids = [u.id for u in users]
        plans = {
            p.employee_id: p
            for p in db.query(TpMonthlyPlan).filter(
                TpMonthlyPlan.employee_id.in_(ids or [0]), TpMonthlyPlan.plan_year == year,
                TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False,  # noqa: E712
            )
        }
        counts: dict[int, tuple[int, int]] = {}
        if plans:
            rows = (
                db.query(
                    TpPlanEntry.plan_id,
                    func.count(TpPlanEntry.id),
                    func.sum(case((TpPlanEntry.day_type == "WORKING", 1), else_=0)),
                )
                .filter(TpPlanEntry.plan_id.in_([p.id for p in plans.values()]), TpPlanEntry.is_deleted == False)  # noqa: E712
                .group_by(TpPlanEntry.plan_id)
                .all()
            )
            counts = {pid: (int(total or 0), int(working or 0)) for pid, total, working in rows}
        managers = self._managers(db, ids)
        names = {u.id: u.full_name for u in db.query(User).filter(
            User.id.in_({p.decided_by for p in plans.values() if p.decided_by} | {0}))}

        out: list[dict[str, Any]] = []
        for u in users:
            code, designation = designation_of.get(u.id, ("", ""))
            if wanted_designations and not ({code.upper(), designation.upper()} & wanted_designations):
                continue
            plan = plans.get(u.id)
            total, working = counts.get(plan.id, (0, 0)) if plan else (0, 0)
            out.append({
                "employee": u.full_name,
                "emp_code": u.registration_code or u.employee_code,
                "role": u.role.code if u.role else "",
                "designation": designation or (u.role.name if u.role else ""),
                "manager": managers.get(u.id, "-") if u.role and u.role.code == "MR" else "Admin",
                "plan_status": STATUS_LABELS.get(plan.status if plan else None, plan.status if plan else ""),
                "working_days": working,
                "planned_days": total,
                "submitted_at": plan.submitted_at.strftime("%d-%m-%Y") if plan and plan.submitted_at else "",
                "decided_by": names.get(plan.decided_by, "") if plan and plan.decided_by else "",
                "decided_at": plan.decided_at.strftime("%d-%m-%Y") if plan and plan.decided_at else "",
                "remarks": (plan.decision_remarks or "") if plan else "",
            })
        return out

    @staticmethod
    def _designations(db: Session) -> dict[int, tuple[str, str]]:
        """employee_id -> (designation code, designation name) from the active hierarchy mapping."""
        rows = (
            db.query(EmployeeTerritoryMapping.employee_id, Designation.code, Designation.name)
            .join(Designation, Designation.id == EmployeeTerritoryMapping.designation_id)
            .filter(EmployeeTerritoryMapping.is_active == True)  # noqa: E712
            .all()
        )
        return {emp: (code or "", name or "") for emp, code, name in rows}

    @staticmethod
    def _managers(db: Session, mr_ids: list[int]) -> dict[int, str]:
        rows = (
            db.query(ManagerMRAssignment.mr_id, User.full_name)
            .join(User, User.id == ManagerMRAssignment.manager_id)
            .filter(
                ManagerMRAssignment.mr_id.in_(mr_ids or [0]),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        )
        return {int(mr): str(name) for mr, name in rows}

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        total = len(items)

        def count(label: str) -> int:
            return sum(1 for i in items if i.get("plan_status") == label)

        approved = count("Approved")
        submitted = total - count("Not Entered") - count("Not Submitted")
        return {
            "total_employees": total,
            "not_entered": count("Not Entered"),
            "not_submitted": count("Not Submitted"),
            "pending_approval": count("Pending Approval"),
            "returned_or_rejected": count("Returned for Correction") + count("Rejected"),
            "approved": approved,
            "submission_compliance": f"{round(submitted / total * 100, 1) if total else 0.0}%",
        }


ReportEngineRegistry.register(TourPlanStatusReport)
