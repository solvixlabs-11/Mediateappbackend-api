"""Field Force Health: one row per employee for the month - plan, attendance, visits and discipline at a glance.

Read-only. Plan status is the Monthly Tour Plan status; off-plan share counts only visits that were tagged.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.modules.attendance.models import Attendance
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions._tp_common import (
    VISIT_RULE,
    as_dict,
    employees_in_scope,
    manager_names,
    month_bounds,
    pct,
    visits_in_range,
)
from app.modules.reports.definitions.tour_plan_status import STATUS_LABELS, resolve_plan_month
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.tourplan.models import TpMonthlyPlan, TpVisitRejection


class FieldForceHealthReport(BaseReport):
    key = "field_force_health"
    extra_filters = frozenset({'filter'})
    title = "Field Force Health"
    group = "Plans & HR"
    description = "Per employee for the month: plan status, attendance, visits per day, off-plan share, refused visits."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER"]
    footer = (f"{VISIT_RULE} Attendance days = days with a check-in. Off-plan share = off-plan / tagged visits. "
              "Refused visits = visits blocked by Tour Plan enforcement.")

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Reg. Code", type="string", align="center"),
            ReportColumn(key="manager", label="Manager", type="string"),
            ReportColumn(key="plan_status", label="Tour Plan", type="status", align="center"),
            ReportColumn(key="attendance_days", label="Attendance Days", type="number", align="right"),
            ReportColumn(key="visit_days", label="Days With Visits", type="number", align="right"),
            ReportColumn(key="visits", label="Visits", type="number", align="right"),
            ReportColumn(key="visits_per_day", label="Visits / Attended Day", type="number", align="right"),
            ReportColumn(key="off_plan", label="Off-Plan Visits", type="number", align="right"),
            ReportColumn(key="off_plan_share", label="Off-Plan Share", type="string", align="right"),
            ReportColumn(key="refused", label="Refused Visits", type="number", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        filters = as_dict(filters)
        start, end = month_bounds(filters)
        year, month = resolve_plan_month(filters)
        users = employees_in_scope(db, filters, user_ids)
        ids = [u.id for u in users]

        plans = {
            p.employee_id: p.status
            for p in db.query(TpMonthlyPlan).filter(
                TpMonthlyPlan.employee_id.in_(ids or [0]), TpMonthlyPlan.plan_year == year,
                TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False,  # noqa: E712
            )
        }
        attendance = dict(
            db.query(Attendance.user_id, func.count(func.distinct(Attendance.date)))
            .filter(Attendance.user_id.in_(ids or [0]), Attendance.date >= start, Attendance.date <= end,
                    Attendance.check_in_time.isnot(None))
            .group_by(Attendance.user_id).all()
        )
        refused = dict(
            db.query(TpVisitRejection.employee_id, func.count(TpVisitRejection.id))
            .filter(TpVisitRejection.employee_id.in_(ids or [0]), TpVisitRejection.activity_date >= start,
                    TpVisitRejection.activity_date <= end, TpVisitRejection.is_deleted == False)  # noqa: E712
            .group_by(TpVisitRejection.employee_id).all()
        )
        by_user: dict[int, list] = defaultdict(list)
        for v in visits_in_range(db, ids, start, end):
            by_user[v.user_id].append(v)
        managers = manager_names(db, ids)

        out: list[dict[str, Any]] = []
        for u in users:
            vs = by_user.get(u.id, [])
            days = int(attendance.get(u.id, 0))
            off = sum(1 for v in vs if v.is_off_plan is True)
            tagged = sum(1 for v in vs if v.is_off_plan is not None)
            out.append({
                "employee": u.full_name,
                "emp_code": u.registration_code or u.employee_code,
                "manager": managers.get(u.id, "-") if u.role and u.role.code == "MR" else "Admin",
                "plan_status": STATUS_LABELS.get(plans.get(u.id), plans.get(u.id) or ""),
                "attendance_days": days,
                "visit_days": len({v.dcr_date for v in vs}),
                "visits": len(vs),
                "visits_per_day": round(len(vs) / days, 1) if days else 0,
                "off_plan": off,
                "off_plan_share": pct(off, tagged),
                "refused": int(refused.get(u.id, 0)),
            })
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        days = sum(i["attendance_days"] for i in items)
        visits = sum(i["visits"] for i in items)
        return {
            "total_employees": len(items),
            "plans_approved": sum(1 for i in items if i["plan_status"] == "Approved"),
            "no_plan_entered": sum(1 for i in items if i["plan_status"] == "Not Entered"),
            "total_visits": visits,
            "visits_per_attended_day": round(visits / days, 1) if days else 0,
            "refused_visits": sum(i["refused"] for i in items),
        }


ReportEngineRegistry.register(FieldForceHealthReport)
