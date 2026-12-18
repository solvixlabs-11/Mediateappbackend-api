"""Tour Plan Report (ERP reference: TourPlan.xlsx): every planned date of the Monthly Tour Plans in a date range.

Reads ``tp_monthly_plans`` / ``tp_plan_entries`` (plus area requests, emergency change requests and route
deviations). One row per employee per planned date, in date order; a date of the range that nobody in the
selection planned gets one blank row, as in the reference.

* TYPE: SCHEDULED (working day), LEAVE, HOLIDAY, ADMIN WORK or MEETING.
* SRC. NAME: the employee's headquarters territory (active territory mapping); the plan itself names cities/areas.
* DEVIATED SRC / CITY / AREA: route deviations raised for that employee and date (submitted or approved) and
  approved emergency area changes.
The existing columns (plan status, change / area request, visits, off-plan visits, remarks) follow the reference ones.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.deviations.models import RouteDeviation
from app.modules.masters.models import Area, City
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions.tour_plan_status import STATUS_LABELS
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    DATE_RANGE_FILTER,
    PEOPLE_FILTERS,
    days_between,
    fmt_date,
    report_people,
    selection_label,
    territories_of,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates
from app.modules.territories.models import Territory
from app.modules.tourplan.models import (
    TpAreaRequest,
    TpChangeRequest,
    TpEntryArea,
    TpEntryWorkingWith,
    TpMonthlyPlan,
    TpPlanEntry,
)
from app.modules.users.models import User

DAY_TYPE_LABELS = {"WORKING": "Working", "ADMIN_WORK": "Admin Work", "HOLIDAY": "Holiday", "LEAVE": "Leave",
                   "MEETING": "Meeting"}
TYPE_CODES = {"WORKING": "SCHEDULED", "ADMIN_WORK": "ADMIN WORK", "HOLIDAY": "HOLIDAY", "LEAVE": "LEAVE",
              "MEETING": "MEETING"}
PLAN_STATUS_FILTER = ["ALL", "APPROVED", "SUBMITTED", "DRAFT", "RETURNED", "REJECTED"]
AREA_REQUEST_LABELS = {"PENDING": "Area request pending", "APPROVED": "Area request approved",
                       "REJECTED": "Area request rejected", "WITHDRAWN": "Area request withdrawn"}


class TourPlanReport(BaseReport):
    key = "tour_plan_report"
    title = "Tour Plan Report"
    group = "Plans & HR"
    description = ("Day-by-day Monthly Tour Plan per employee: type, headquarters, planned city and areas, Working "
                   "With and route deviations, with plan status and visits.")
    landscape = True
    erp_layout = True
    max_range_days = 366
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [
        DATE_RANGE_FILTER, *PEOPLE_FILTERS,
        {"name": "plan_status", "label": "Plan Status", "type": "select", "options": PLAN_STATUS_FILTER,
         "default": "ALL"},
    ]
    footer = ("Every plan day of the plans in scope with the plan's current status; deleted plans and days are not "
              "shown. A date nobody planned is a blank row. SRC. NAME = the employee's headquarters territory. "
              "Deviations = route deviations (submitted or approved) and approved emergency area changes.")

    def get_columns(self) -> list[ReportColumn]:
        def s(key: str, label: str, align: str = "left") -> ReportColumn:
            return ReportColumn(key=key, label=label, type="string", align=align)

        return [
            s("date", "DATE", "center"), s("type", "TYPE", "center"), s("employee", "EMP. NAME"),
            s("src_name", "SRC. NAME"), s("city", "CITY"), s("area", "AREAS"), s("working_with", "WORKING WITH"),
            s("deviated_src", "DEVIATED SRC"), s("deviated_city", "DEVIATED CITY"),
            s("deviated_area", "DEVIATED AREA"),
            ReportColumn(key="plan_status", label="PLAN STATUS", type="status", align="center"),
            s("change", "CHANGE / AREA REQUEST"),
            ReportColumn(key="visits", label="VISITS", type="number", align="right"),
            ReportColumn(key="off_plan_visits", label="OFF-PLAN VISITS", type="number", align="right"),
            s("remarks", "REMARKS"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        from_d, to_d = ist_dates(start_utc, end_utc)
        if not from_d or not to_d:
            return []
        people = report_people(db, filters, user_ids)
        q = (
            db.query(TpPlanEntry, TpMonthlyPlan, User)
            .join(TpMonthlyPlan, TpMonthlyPlan.id == TpPlanEntry.plan_id)
            .join(User, User.id == TpMonthlyPlan.employee_id)
            .filter(
                TpPlanEntry.work_date >= from_d,
                TpPlanEntry.work_date <= to_d,
                TpPlanEntry.is_deleted == False,  # noqa: E712
                TpMonthlyPlan.is_deleted == False,  # noqa: E712
                TpMonthlyPlan.employee_id.in_([u.id for u in people] or [0]),
            )
        )
        plan_status = str(filters.get("plan_status") or "ALL").upper()
        if plan_status != "ALL":
            q = q.filter(TpMonthlyPlan.status == plan_status)
        rows = q.order_by(TpPlanEntry.work_date.asc(), User.full_name.asc()).all()
        out: list[dict[str, Any]] = []
        if rows:
            out = self._plan_rows(db, rows, from_d, to_d)
        planned = {r["_date"] for r in out}
        for d in days_between(from_d, to_d):
            if d not in planned:
                out.append({"_date": d, "_name": "", "date": fmt_date(d), "type": "", "employee": "", "src_name": "",
                            "city": "", "area": "", "working_with": "", "deviated_src": "", "deviated_city": "",
                            "deviated_area": "", "plan_status": "", "change": "", "visits": None,
                            "off_plan_visits": None, "remarks": ""})
        out.sort(key=lambda r: (r["_date"], r["_name"].lower()))
        for r in out:
            r.pop("_date")
            r.pop("_name")
        return out

    def _plan_rows(self, db: Session, rows: list[Any], from_d: date, to_d: date) -> list[dict[str, Any]]:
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
        employee_ids = {p.employee_id for _, p, _ in rows}
        deviations: dict[tuple[int, date], list[RouteDeviation]] = defaultdict(list)
        for dv in db.query(RouteDeviation).filter(
            RouteDeviation.user_id.in_(employee_ids), RouteDeviation.deviation_date >= from_d,
            RouteDeviation.deviation_date <= to_d, RouteDeviation.status.in_(("SUBMITTED", "APPROVED")),
            RouteDeviation.is_deleted == False,  # noqa: E712
        ).order_by(RouteDeviation.id):
            deviations[(dv.user_id, dv.deviation_date)].append(dv)
        dev_area_ids = {dv.area_id for lst in deviations.values() for dv in lst if dv.area_id}
        dev_city_ids = {dv.city_id for lst in deviations.values() for dv in lst if dv.city_id}
        dev_terr_ids = {dv.territory_id for lst in deviations.values() for dv in lst if dv.territory_id}
        areas.update({
            a.id: (a.name, c.name)
            for a, c in db.query(Area, City).join(City, City.id == Area.city_id).filter(Area.id.in_(dev_area_ids | {0}))
        })
        cities.update({c.id: c.name for c in db.query(City).filter(City.id.in_(dev_city_ids | {0}))})
        dev_terrs = {t.id: t.name for t in db.query(Territory).filter(Territory.id.in_(dev_terr_ids | {0}))}
        hq = territories_of(db, employee_ids)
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
            dev_src: list[str] = []
            dev_city: list[str] = []
            dev_area: list[str] = []
            for dv in deviations.get((plan.employee_id, entry.work_date), []):
                if dv.territory_id and dev_terrs.get(dv.territory_id):
                    dev_src.append(dev_terrs[dv.territory_id])
                if dv.area_id:
                    a_name, c_name = areas.get(dv.area_id, ("", ""))
                    dev_area.append(a_name)
                    dev_city.append(c_name)
                elif dv.city_id:
                    dev_city.append(cities.get(dv.city_id, ""))
            if cr:
                to_area, to_city = areas.get(cr.to_area_id, ("", ""))
                change = f"Change to {to_area}: {'pending' if cr.status == 'PENDING' else 'approved'}"
                if cr.status == "APPROVED":
                    dev_area.append(to_area)
                    dev_city.append(to_city)
            counts = visit_counts.get((plan.employee_id, entry.work_date), (0, 0))
            out.append({
                "_date": entry.work_date,
                "_name": user.full_name,
                "date": fmt_date(entry.work_date),
                "type": TYPE_CODES.get(entry.day_type, entry.day_type),
                "employee": user.full_name,
                "src_name": hq.get(plan.employee_id, ("", ""))[0],
                "city": city,
                "area": area,
                "working_with": ", ".join(names[u] for u in people.get(entry.id, []) if u in names),
                "deviated_src": ", ".join(dict.fromkeys(x for x in dev_src if x)),
                "deviated_city": ", ".join(dict.fromkeys(x for x in dev_city if x)),
                "deviated_area": ", ".join(dict.fromkeys(x for x in dev_area if x)),
                "plan_status": STATUS_LABELS.get(plan.status, plan.status),
                "change": change,
                "visits": counts[0],
                "off_plan_visits": counts[1],
                "remarks": entry.remarks or "",
            })
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        planned = [i for i in items if i.get("employee")]
        return {
            "planned_dates": len(planned),
            "unplanned_dates": len(items) - len(planned),
            "employees": len({i["employee"] for i in planned}),
            "scheduled_days": sum(1 for i in planned if i["type"] == "SCHEDULED"),
            "leave_days": sum(1 for i in planned if i["type"] == "LEAVE"),
            "approved_dates": sum(1 for i in planned if i["plan_status"] == "Approved"),
            "pending_dates": sum(1 for i in planned if i["plan_status"] == "Pending Approval"),
            "deviated_days": sum(1 for i in planned if i["deviated_area"] or i["deviated_city"] or i["deviated_src"]),
            "open_change_requests": sum(1 for i in planned if i["change"].endswith("pending")),
            "visits": sum(int(i.get("visits") or 0) for i in planned),
            "off_plan_visits": sum(int(i.get("off_plan_visits") or 0) for i in planned),
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        first, last = ctx["period"]
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("EMP. NAMES", selection_label(ctx["db"], filters, people)),
            ("From Date", fmt_date(first)),
            ("To Date", fmt_date(last)),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(TourPlanReport)
