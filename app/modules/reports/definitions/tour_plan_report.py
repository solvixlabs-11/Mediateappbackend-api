"""Tour Plan Report: every planned date of the Monthly Tour Plans (v2) in a date range.

Reads ``tp_monthly_plans`` / ``tp_plan_entries`` (plus area requests and emergency change requests). The old
``tour_programs`` table is not used any more. One row per employee per planned date.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.masters.models import Area, City
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions.tour_plan_status import STATUS_LABELS
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import resolve_date_range
from app.modules.tourplan.models import (
    TpAreaRequest,
    TpChangeRequest,
    TpEntryArea,
    TpEntryWorkingWith,
    TpMonthlyPlan,
    TpPlanEntry,
)
from app.modules.users.models import User

DAY_TYPE_LABELS = {"WORKING": "Working", "WEEKLY_OFF": "Weekly Off", "HOLIDAY": "Holiday", "LEAVE": "Leave",
                   "MEETING": "Meeting"}
AREA_REQUEST_LABELS = {"PENDING": "Area request pending", "APPROVED": "Area request approved",
                       "REJECTED": "Area request rejected", "WITHDRAWN": "Area request withdrawn"}


def _get(filters: Any, name: str) -> Any:
    return filters.get(name) if isinstance(filters, dict) else getattr(filters, name, None)


class TourPlanReport(BaseReport):
    key = "tour_plan_report"
    title = "Tour Plan Report"
    group = "Plans & HR"
    description = "Planned working area, Working With and day type per employee per date (Monthly Tour Plan)."
    landscape = True
    footer = "Shows every plan day of the plans in scope with the plan's current status (draft, pending, approved ...); deleted plans and days are not shown."
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="date", label="Date", type="string", align="center"),
            ReportColumn(key="day", label="Day", type="string", align="center"),
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Reg. Code", type="string", align="center"),
            ReportColumn(key="plan_status", label="Plan Status", type="status", align="center"),
            ReportColumn(key="day_type", label="Day Type", type="string", align="center"),
            ReportColumn(key="area", label="Planned Area(s)", type="string"),
            ReportColumn(key="city", label="City", type="string"),
            ReportColumn(key="working_with", label="Working With", type="string"),
            ReportColumn(key="change", label="Change / Area Request", type="string"),
            ReportColumn(key="visits", label="Visits", type="number", align="right"),
            ReportColumn(key="off_plan_visits", label="Off-plan Visits", type="number", align="right"),
            ReportColumn(key="remarks", label="Remarks", type="string"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        date_range = _get(filters, "date_range")
        if isinstance(date_range, dict):
            _, _, from_d, to_d = resolve_date_range(date_range.get("from"), date_range.get("to"))
        else:
            _, _, from_d, to_d = resolve_date_range(_get(filters, "from_date"), _get(filters, "to_date"))

        q = (
            db.query(TpPlanEntry, TpMonthlyPlan, User)
            .join(TpMonthlyPlan, TpMonthlyPlan.id == TpPlanEntry.plan_id)
            .join(User, User.id == TpMonthlyPlan.employee_id)
            .filter(
                TpPlanEntry.work_date >= from_d,
                TpPlanEntry.work_date <= to_d,
                TpPlanEntry.is_deleted == False,  # noqa: E712
                TpMonthlyPlan.is_deleted == False,  # noqa: E712
            )
        )
        if user_ids is not None:
            q = q.filter(TpMonthlyPlan.employee_id.in_(user_ids or [0]))
        rows = q.order_by(TpPlanEntry.work_date.asc(), User.full_name.asc()).all()
        if not rows:
            return []

        # every area / new-area request and Working With person of a day (child tables; older rows fall back to the
        # single fields on the entry)
        entry_ids = [e.id for e, _, _ in rows]
        sources: dict[int, list[tuple[int | None, int | None]]] = defaultdict(list)
        for ea in (db.query(TpEntryArea).filter(TpEntryArea.entry_id.in_(entry_ids))
                   .order_by(TpEntryArea.sort_order, TpEntryArea.id)):
            sources[ea.entry_id].append((ea.area_id, ea.area_request_id))
        people: dict[int, list[int]] = defaultdict(list)
        for ew in (db.query(TpEntryWorkingWith).filter(TpEntryWorkingWith.entry_id.in_(entry_ids))
                   .order_by(TpEntryWorkingWith.sort_order, TpEntryWorkingWith.id)):
            people[ew.entry_id].append(ew.user_id)
        for e, _, _ in rows:
            if e.id not in sources and (e.area_id or e.area_request_id):
                sources[e.id] = [(e.area_id, None if e.area_id else e.area_request_id)]
            if e.id not in people and e.working_with_user_id:
                people[e.id] = [e.working_with_user_id]
        request_ids = {r for src in sources.values() for _, r in src if r}
        requests = {r.id: r for r in db.query(TpAreaRequest).filter(TpAreaRequest.id.in_(request_ids | {0}))}
        area_ids = {a for src in sources.values() for a, _ in src if a} | {
            r.area_id for r in requests.values() if r.area_id}
        changes: dict[int, TpChangeRequest] = {}
        change_rows = (
            db.query(TpChangeRequest)
            .filter(
                TpChangeRequest.entry_id.in_([e.id for e, _, _ in rows]),
                TpChangeRequest.status.in_(("PENDING", "APPROVED")),
                TpChangeRequest.is_deleted == False,  # noqa: E712
            )
            .order_by(TpChangeRequest.created_at.asc(), TpChangeRequest.id.asc())
        )
        for cr in change_rows:
            changes[cr.entry_id] = cr  # the latest pending/approved request wins
            area_ids.add(cr.to_area_id)
        areas = {
            a.id: (a.name, c.name)
            for a, c in db.query(Area, City).join(City, City.id == Area.city_id).filter(Area.id.in_(area_ids | {0}))
        }
        city_ids = {r.city_id for r in requests.values() if r.city_id}
        cities = {c.id: c.name for c in db.query(City).filter(City.id.in_(city_ids | {0}))}
        visit_counts: dict[tuple[int, date], tuple[int, int]] = {
            (int(uid), day): (int(total or 0), int(off or 0))
            for uid, day, total, off in db.query(
                DcrVisit.user_id, DcrVisit.dcr_date, func.count(DcrVisit.id),
                func.sum(case((DcrVisit.is_off_plan == True, 1), else_=0)),  # noqa: E712
            )
            .filter(
                DcrVisit.user_id.in_({p.employee_id for _, p, _ in rows}),
                DcrVisit.dcr_date >= from_d, DcrVisit.dcr_date <= to_d, DcrVisit.deleted_at.is_(None),
            )
            .group_by(DcrVisit.user_id, DcrVisit.dcr_date)
        }
        with_ids = {u for ids in people.values() for u in ids}
        names = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(with_ids | {0}))}

        out: list[dict[str, Any]] = []
        for entry, plan, user in rows:
            area_names: list[str] = []
            city_names: list[str] = []
            notes: list[str] = []
            for area_id, request_id in sources.get(entry.id, []):
                name, city_name = "", ""
                if area_id:
                    name, city_name = areas.get(area_id, ("", ""))
                elif request_id in requests:
                    req = requests[request_id]
                    if req.area_id:
                        name, city_name = areas.get(req.area_id, ("", ""))
                    else:
                        name, city_name = req.requested_area_name or "", cities.get(req.city_id or 0, "")
                    notes.append(AREA_REQUEST_LABELS.get(req.status, req.status))
                if name and name not in area_names:
                    area_names.append(name)
                if city_name and city_name not in city_names:
                    city_names.append(city_name)
            area, city, change = ", ".join(area_names), ", ".join(city_names), "; ".join(dict.fromkeys(notes))
            cr = changes.get(entry.id)
            if cr:
                to_area = areas.get(cr.to_area_id, ("", ""))[0]
                change = f"Change to {to_area}: {'pending' if cr.status == 'PENDING' else 'approved'}"
            out.append({
                "date": entry.work_date.strftime("%d-%m-%Y"),
                "day": entry.work_date.strftime("%a"),
                "employee": user.full_name,
                "emp_code": user.registration_code or user.employee_code,
                "plan_status": STATUS_LABELS.get(plan.status, plan.status),
                "day_type": DAY_TYPE_LABELS.get(entry.day_type, entry.day_type),
                "area": area,
                "city": city,
                "working_with": ", ".join(names[u] for u in people.get(entry.id, []) if u in names),
                "change": change,
                "remarks": entry.remarks or "",
                "visits": visit_counts.get((plan.employee_id, entry.work_date), (0, 0))[0],
                "off_plan_visits": visit_counts.get((plan.employee_id, entry.work_date), (0, 0))[1],
            })
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "planned_dates": len(items),
            "employees": len({i["emp_code"] for i in items}),
            "working_days": sum(1 for i in items if i["day_type"] == "Working"),
            "approved_dates": sum(1 for i in items if i["plan_status"] == "Approved"),
            "pending_dates": sum(1 for i in items if i["plan_status"] == "Pending Approval"),
            "open_change_requests": sum(1 for i in items if i["change"].endswith("pending")),
            "visits": sum(int(i.get("visits", 0)) for i in items),
            "off_plan_visits": sum(int(i.get("off_plan_visits", 0)) for i in items),
        }


ReportEngineRegistry.register(TourPlanReport)
