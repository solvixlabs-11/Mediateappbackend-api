"""MR_Deviation_Report."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.deviations.models import RouteDeviation
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import field_users, ist_dates, visit_conditions


class MrDeviationReport(BaseReport):
    key = "deviation_report"
    title = "MR_Deviation_Report"
    group = "Field Activity"
    description = "Calls on and off the approved Monthly Tour Plan, and deviation requests."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    footer = (
        "Total = counted calls in the period; On-plan / Off-plan = calls tagged against the approved Monthly Tour "
        "Plan when they were recorded (calls not evaluated, e.g. hospital or older calls, are in Total only); "
        "Adherence = on-plan share of the evaluated calls; Requests = deviation requests for days in the period. "
        "Adherence: NORMAL at 80% or more, MODERATE at 50% or more."
    )

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="total_calls", label="Total Calls", type="number", align="right"),
            ReportColumn(key="on_plan_calls", label="On-plan Calls", type="number", align="right"),
            ReportColumn(key="off_plan_calls", label="Off-plan Calls", type="number", align="right"),
            ReportColumn(key="adherence_pct", label="Adherence %", type="percent", align="right"),
            ReportColumn(key="deviation_requests", label="Deviation Requests", type="number", align="right"),
            ReportColumn(key="deviation_type", label="Deviation Type", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        users = field_users(db, user_ids)
        ids = [u.id for u in users] or [0]
        first, last = ist_dates(start_utc, end_utc)
        visits = select(DcrVisit.user_id, DcrVisit.is_off_plan).where(
            DcrVisit.user_id.in_(ids), *visit_conditions(None, start_utc, end_utc)
        )
        devs = select(RouteDeviation).where(RouteDeviation.user_id.in_(ids), RouteDeviation.is_deleted == False)  # noqa: E712
        if first and last:
            devs = devs.where(RouteDeviation.deviation_date >= first, RouteDeviation.deviation_date <= last)

        totals: dict[int, list[int]] = {}  # user -> [total, on-plan, off-plan]
        for user_id, off in db.execute(visits).all():
            row = totals.setdefault(user_id, [0, 0, 0])
            row[0] += 1
            if off is not None:  # NULL = not evaluated against the plan
                row[2 if off else 1] += 1
        requests: dict[int, int] = {}
        for d in db.execute(devs).scalars().all():
            requests[d.user_id] = requests.get(d.user_id, 0) + 1

        rows = []
        for u in users:
            total, on_plan, off_plan = totals.get(u.id, [0, 0, 0])
            evaluated = on_plan + off_plan
            adh = round(on_plan / evaluated * 100, 1) if evaluated else None
            kind = "NO_PLAN" if adh is None else ("NORMAL" if adh >= 80 else ("MODERATE_DEVIATION" if adh >= 50 else "HIGH_DEVIATION"))
            rows.append({
                "employee": u.full_name,
                "total_calls": total,
                "on_plan_calls": on_plan,
                "off_plan_calls": off_plan,
                "adherence_pct": f"{adh}%" if adh is not None else "-",
                "deviation_requests": requests.get(u.id, 0),
                "deviation_type": kind,
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_evaluated": len(items),
            "normal_adherence_count": sum(1 for i in items if i.get("deviation_type") == "NORMAL"),
        }

ReportEngineRegistry.register(MrDeviationReport)
