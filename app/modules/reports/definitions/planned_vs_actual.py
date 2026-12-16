"""Planned vs Actual: for each employee and date, the approved plan against the visits actually made.

Plan side = APPROVED Monthly Tour Plans only. Visit side = the visit's own Tour Plan tags (``is_off_plan``), so visits
recorded before tagging existed show as "Not tagged" instead of being guessed. Read-only.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.masters.models import Area
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions._tp_common import (
    VISIT_RULE,
    as_dict,
    employees_in_scope,
    month_bounds,
    visits_in_range,
)
from app.modules.reports.definitions.tour_plan_report import DAY_TYPE_LABELS
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.tourplan.models import TpEntryArea, TpMonthlyPlan, TpPlanEntry

ADHERENCE_NOTE = "Plan = approved Monthly Tour Plans only."


class PlannedVsActualReport(BaseReport):
    key = "planned_vs_actual"
    extra_filters = frozenset({'filter'})
    title = "Planned vs Actual"
    group = "Plans & HR"
    description = "Approved tour plan day by day against the visits made: on-plan, off-plan and deviations."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER"]
    footer = f"{ADHERENCE_NOTE} {VISIT_RULE} 'Not tagged' = visit recorded before plan tagging, or not evaluated."

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="date", label="Date", type="date", align="center"),
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="day_type", label="Planned Day", type="string", align="center"),
            ReportColumn(key="planned_areas", label="Planned Area(s)", type="string"),
            ReportColumn(key="visits", label="Visits", type="number", align="right"),
            ReportColumn(key="on_plan", label="On Plan", type="number", align="right"),
            ReportColumn(key="off_plan", label="Off Plan", type="number", align="right"),
            ReportColumn(key="not_tagged", label="Not Tagged", type="number", align="right"),
            ReportColumn(key="with_deviation", label="With Deviation", type="number", align="right"),
            ReportColumn(key="result", label="Result", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        filters = as_dict(filters)
        start, end = month_bounds(filters)
        users = employees_in_scope(db, filters, user_ids)
        ids = [u.id for u in users]
        names = {u.id: u.full_name for u in users}

        entries = (
            db.query(TpPlanEntry, TpMonthlyPlan.employee_id)
            .join(TpMonthlyPlan, TpMonthlyPlan.id == TpPlanEntry.plan_id)
            .filter(
                TpMonthlyPlan.employee_id.in_(ids or [0]), TpMonthlyPlan.status == "APPROVED",
                TpMonthlyPlan.is_deleted == False, TpPlanEntry.is_deleted == False,  # noqa: E712
                TpPlanEntry.work_date >= start, TpPlanEntry.work_date <= end,
            )
            .all()
        )
        entry_ids = [e.id for e, _ in entries]
        area_names: dict[int, list[str]] = defaultdict(list)
        if entry_ids:
            rows = (
                db.query(TpEntryArea.entry_id, Area.name, TpEntryArea.area_request_id)
                .outerjoin(Area, Area.id == TpEntryArea.area_id)
                .filter(TpEntryArea.entry_id.in_(entry_ids), TpEntryArea.is_deleted == False)  # noqa: E712
                .order_by(TpEntryArea.sort_order.asc())
                .all()
            )
            for entry_id, name, request_id in rows:
                area_names[entry_id].append(name or ("Requested area" if request_id else ""))

        plan_by_day = {(emp, e.work_date): e for e, emp in entries}
        visits_by_day: dict[tuple[int, Any], list] = defaultdict(list)
        for v in visits_in_range(db, ids, start, end):
            visits_by_day[(v.user_id, v.dcr_date)].append(v)

        out: list[dict[str, Any]] = []
        for key in sorted(set(plan_by_day) | set(visits_by_day), key=lambda k: (names.get(k[0], ""), k[1])):
            emp, day = key
            entry = plan_by_day.get(key)
            vs = visits_by_day.get(key, [])
            on = sum(1 for v in vs if v.is_off_plan is False)
            off = sum(1 for v in vs if v.is_off_plan is True)
            untagged = len(vs) - on - off
            with_dev = sum(1 for v in vs if v.is_off_plan and v.deviation_id)
            if entry is None:
                result = "No Approved Plan"
            elif entry.day_type != "WORKING":
                result = "Visited On Non-Working Day" if vs else "Not Working Day"
            elif not vs:
                result = "Planned, No Visits"
            elif off and with_dev != off:
                result = "Off Plan"
            elif off:
                result = "Deviation Covered"
            elif untagged and not on:
                result = "Not Tagged"
            else:
                result = "As Planned"
            out.append({
                "date": day.isoformat(),
                "employee": names.get(emp, f"User #{emp}"),
                "day_type": DAY_TYPE_LABELS.get(entry.day_type, entry.day_type) if entry else "-",
                "planned_areas": ", ".join(a for a in area_names.get(entry.id, []) if a) or "-" if entry else "-",
                "visits": len(vs), "on_plan": on, "off_plan": off, "not_tagged": untagged,
                "with_deviation": with_dev, "result": result,
            })
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        visits = sum(i["visits"] for i in items)
        off = sum(i["off_plan"] for i in items)
        return {
            "days_shown": len(items),
            "total_visits": visits,
            "on_plan_visits": sum(i["on_plan"] for i in items),
            "off_plan_visits": off,
            "not_tagged_visits": sum(i["not_tagged"] for i in items),
            "planned_days_without_visits": sum(1 for i in items if i["result"] == "Planned, No Visits"),
        }


ReportEngineRegistry.register(PlannedVsActualReport)
