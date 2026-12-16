"""MR_Deviation_Report."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit, PlannedVisit
from app.modules.deviations.models import RouteDeviation
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import field_users, ist_dates, visit_conditions


class MrDeviationReport(BaseReport):
    key = "deviation_report"
    title = "MR_Deviation_Report"
    group = "Field Activity"
    description = "Planned visits done on the planned day, off-plan calls and deviation requests."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    footer = (
        "Planned = customer visits planned for days in the period; Done = planned visits with a call to that "
        "customer on the planned day; Off-plan = calls tagged off the approved Tour Plan; Requests = deviation "
        "requests for days in the period. Adherence: NORMAL at 80% or more, MODERATE at 50% or more."
    )

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="planned", label="Planned Visits", type="number", align="right"),
            ReportColumn(key="completed", label="Planned & Done", type="number", align="right"),
            ReportColumn(key="adherence_pct", label="Adherence %", type="percent", align="right"),
            ReportColumn(key="off_plan_calls", label="Off-plan Calls", type="number", align="right"),
            ReportColumn(key="deviation_requests", label="Deviation Requests", type="number", align="right"),
            ReportColumn(key="deviation_type", label="Deviation Type", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        users = field_users(db, user_ids)
        ids = [u.id for u in users] or [0]
        first, last = ist_dates(start_utc, end_utc)
        plans = select(PlannedVisit).where(PlannedVisit.user_id.in_(ids), PlannedVisit.status != "CANCELLED")
        visits = select(DcrVisit).where(DcrVisit.user_id.in_(ids), *visit_conditions(None, start_utc, end_utc))
        devs = select(RouteDeviation).where(RouteDeviation.user_id.in_(ids), RouteDeviation.is_deleted == False)  # noqa: E712
        if first and last:
            plans = plans.where(PlannedVisit.plan_date >= first, PlannedVisit.plan_date <= last)
            devs = devs.where(RouteDeviation.deviation_date >= first, RouteDeviation.deviation_date <= last)

        def customer(x: Any) -> tuple:
            return (x.customer_type, x.doctor_id or x.chemist_id or x.stockist_id or x.hospital_id)

        done_keys = {(v.user_id, v.dcr_date, *customer(v)) for v in db.execute(visits).scalars().all()}
        off_plan: dict[int, int] = {}
        for v in db.execute(visits.where(DcrVisit.is_off_plan == True)).scalars().all():  # noqa: E712
            off_plan[v.user_id] = off_plan.get(v.user_id, 0) + 1
        planned: dict[int, list[Any]] = {}
        for pv in db.execute(plans).scalars().all():
            planned.setdefault(pv.user_id, []).append(pv)
        requests: dict[int, int] = {}
        for d in db.execute(devs).scalars().all():
            requests[d.user_id] = requests.get(d.user_id, 0) + 1

        rows = []
        for u in users:
            mine = planned.get(u.id, [])
            done = sum(1 for pv in mine if (u.id, pv.plan_date, *customer(pv)) in done_keys)
            adh = round(done / len(mine) * 100, 1) if mine else None
            kind = "NO_PLAN" if adh is None else ("NORMAL" if adh >= 80 else ("MODERATE_DEVIATION" if adh >= 50 else "HIGH_DEVIATION"))
            rows.append({
                "employee": u.full_name,
                "planned": len(mine),
                "completed": done,
                "adherence_pct": f"{adh}%" if adh is not None else "-",
                "off_plan_calls": off_plan.get(u.id, 0),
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
