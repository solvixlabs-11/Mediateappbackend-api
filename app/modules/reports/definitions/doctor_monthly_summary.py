"""MR Doctor Wise Monthly Summary (ERP reference: MR_Doctor_Wise_Monthly_Summary.xlsx).

One row per doctor per assigned employee (``customer_assignments`` active at any time in the period), sorted by
doctor name. For every month in the period: NO OF VISITED <MMM> (that employee's counted visits to the doctor)
and <MMM> (the visit dates).

Blank by design (no such data in this system): DIVISION and DOCTOR TYPE (doctors carry no division / doctor-type
link). MONTHLY BUSSINESS is left out (business / POB metrics were removed; owner decision 2026-12-18).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.customers.models import CustomerAssignment, Doctor, Hospital, HospitalDoctor
from app.modules.masters.models import Area, City, District, State
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    DATE_RANGE_FILTER,
    PEOPLE_FILTERS,
    VISIT_RULE,
    counted_visits,
    days_between,
    fmt_date,
    naive_utc,
    report_people,
    selection_label,
    territories_of,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import IST, id_values, ist_dates


def _months(first: date, last: date) -> list[tuple[int, int]]:
    return sorted({(d.year, d.month) for d in days_between(first, last)})


def _period(filters: dict[str, Any]) -> tuple[date | None, date | None]:
    from app.modules.reports.engine.catalog import period_from_filters

    _, _, first, last = period_from_filters(filters, max_days=366)
    return first, last


def _month_label(y: int, m: int, multi_year: bool) -> str:
    text = date(y, m, 1).strftime("%b").upper()
    return f"{text}-{y % 100:02d}" if multi_year else text


class MrDoctorWiseMonthlySummaryReport(BaseReport):
    key = "doctor_monthly_summary"
    title = "MR Doctor Wise Monthly Summary"
    group = "Doctor & Customer"
    description = ("Doctor master details, assigned employee and territory, and month-wise visit counts and "
                   "visit dates for each assigned doctor.")
    landscape = True
    erp_layout = True
    max_range_days = 366
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [
        DATE_RANGE_FILTER, *PEOPLE_FILTERS,
        {"name": "doctor_status", "label": "Doctor Status", "type": "select",
         "options": ["ACTIVE", "INACTIVE", "ALL"], "default": "ACTIVE"},
        {"name": "districts", "label": "District", "type": "multi_select", "source": "districts"},
        {"name": "cities", "label": "City", "type": "multi_select", "source": "cities"},
    ]
    footer = (f"Rows: doctors assigned to the employee at any time in the period. Visit counts: that employee's "
              f"visits to the doctor. {VISIT_RULE} DIVISION and DOCTOR TYPE are not recorded for doctors.")

    def get_columns(self) -> list[ReportColumn]:
        return self.columns_for({})

    def columns_for(self, filters: dict[str, Any]) -> list[ReportColumn]:
        def s(key: str, label: str, align: str = "left") -> ReportColumn:
            return ReportColumn(key=key, label=label, type="string", align=align)

        cols = [
            s("name", "NAME"), s("hospital_name", "HOSPITAL NAME"), s("hospital_category", "HOSPITAL CATEGORY NAME"),
            s("mobile", "MOBILE NO.", "center"), s("emp_name", "ASSIGNED EMP. NAME"),
            s("terr_code", "ASSIGNED TERR. CODE", "center"), s("terr_name", "ASSIGNED TERR. NAME"),
            s("division", "DIVISION"), s("speciality", "SPECIALITY"), s("qualification", "QUALIFICATION"),
            s("doctor_type", "DOCTOR TYPE"), s("category", "CATEGORY", "center"), s("area", "AREA"),
            s("city", "CITY"), s("district", "DISTRICT"), s("state", "STATE"),
        ]
        first, last = _period(filters)
        if first and last:
            months = _months(first, last)
            multi = len({y for y, _ in months}) > 1
            for y, m in months:
                lbl = _month_label(y, m, multi)
                cols.append(ReportColumn(key=f"n_{y}_{m:02d}", label=f"NO OF VISITED {lbl}", type="number",
                                         align="right"))
                cols.append(s(f"v_{y}_{m:02d}", lbl))
        return cols

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        if not first or not last:
            return []
        people = report_people(db, filters, user_ids)
        names = {u.id: u.full_name for u in people}
        start = datetime(first.year, first.month, first.day, tzinfo=IST)
        end = datetime(last.year, last.month, last.day, 23, 59, 59, tzinfo=IST)

        q = (
            select(CustomerAssignment, Doctor)
            .join(Doctor, Doctor.id == CustomerAssignment.doctor_id)
            .where(
                CustomerAssignment.customer_type == "DOCTOR",
                CustomerAssignment.employee_id.in_(list(names) or [0]),
                CustomerAssignment.assigned_at <= naive_utc(end),
                or_(CustomerAssignment.unassigned_at.is_(None), CustomerAssignment.unassigned_at >= naive_utc(start)),
                Doctor.is_deleted == False,  # noqa: E712
            )
        )
        status = str(filters.get("doctor_status") or "ACTIVE").upper()
        if status == "ACTIVE":
            q = q.where(Doctor.is_active == True)  # noqa: E712
        elif status == "INACTIVE":
            q = q.where(Doctor.is_active == False)  # noqa: E712
        cities, districts = id_values(filters.get("cities")), id_values(filters.get("districts"))
        if cities:
            q = q.where(Doctor.area_id.in_(select(Area.id).where(Area.city_id.in_(cities))))
        if districts:
            q = q.where(Doctor.area_id.in_(
                select(Area.id).join(City, City.id == Area.city_id).where(City.district_id.in_(districts))))
        pairs: dict[tuple[int, int], Doctor] = {}
        for a, d in db.execute(q).all():
            pairs[(d.id, a.employee_id)] = d  # one row per doctor per employee even if re-assigned in the period
        if not pairs:
            return []

        doctor_ids = {d for d, _ in pairs}
        geo: dict[int, tuple[str, str, str, str]] = {}
        area_ids = {d.area_id for d in pairs.values() if d.area_id}
        for area, city, district, state in db.execute(
            select(Area.id, City.name, District.name, State.name)
            .join(City, City.id == Area.city_id)
            .outerjoin(District, District.id == City.district_id)
            .join(State, State.id == City.state_id)
            .where(Area.id.in_(area_ids or {0}))
        ).all():
            geo[area] = (city or "", district or "", state or "", "")
        area_names = {a.id: a.name for a in db.execute(select(Area).where(Area.id.in_(area_ids or {0}))).scalars()}
        links: dict[int, list[tuple[bool, Hospital]]] = defaultdict(list)
        for hd, h in db.execute(
            select(HospitalDoctor, Hospital).join(Hospital, Hospital.id == HospitalDoctor.hospital_id)
            .where(HospitalDoctor.doctor_id.in_(doctor_ids))
        ).all():
            links[hd.doctor_id].append((bool(hd.is_primary), h))
        visits: dict[tuple[int, int], dict[tuple[int, int], list[date]]] = defaultdict(lambda: defaultdict(list))
        for v in counted_visits(db, list(names), first, last):
            if v.customer_type == "DOCTOR" and (v.doctor_id, v.user_id) in pairs:
                visits[(v.doctor_id, v.user_id)][(v.dcr_date.year, v.dcr_date.month)].append(v.dcr_date)
        terr = territories_of(db, set(names))
        months = _months(first, last)

        rows = []
        for (doc_id, emp_id), d in pairs.items():
            linked = sorted(links.get(doc_id, []), key=lambda x: (not x[0], x[1].name))
            city, district, state, _ = geo.get(d.area_id or 0, ("", "", "", ""))
            t_name, t_code = terr.get(emp_id, ("", ""))
            row: dict[str, Any] = {
                "name": d.full_name,
                "hospital_name": ", ".join(h.name for _, h in linked) or (d.clinic_name or ""),
                "hospital_category": ", ".join(dict.fromkeys(h.type for _, h in linked if h.type)),
                "mobile": d.phone or "",
                "emp_name": names.get(emp_id, ""),
                "terr_code": t_code,
                "terr_name": t_name,
                "division": "",
                "speciality": d.specialization or "",
                "qualification": d.qualification or "",
                "doctor_type": "",
                "category": d.category or "",
                "area": area_names.get(d.area_id or 0, ""),
                "city": city,
                "district": district,
                "state": state,
            }
            for y, m in months:
                dates = sorted(visits.get((doc_id, emp_id), {}).get((y, m), []))
                row[f"n_{y}_{m:02d}"] = len(dates)
                row[f"v_{y}_{m:02d}"] = ", ".join(fmt_date(x) for x in dates)
            rows.append(row)
        rows.sort(key=lambda r: (r["name"].lower(), r["emp_name"].lower()))
        return rows

    def total_row(self, items: list[dict[str, Any]], filters: dict[str, Any]) -> dict[str, Any] | None:
        if not items:
            return None
        out: dict[str, Any] = {"name": "TOTAL"}
        for k in items[0]:
            if k.startswith("n_"):
                out[k] = sum(int(i.get(k) or 0) for i in items)
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        visits = sum(int(v) for i in items for k, v in i.items() if k.startswith("n_"))
        visited = sum(1 for i in items if any(int(v) for k, v in i.items() if k.startswith("n_")))
        return {
            "doctor_rows": len(items),
            "doctors": len({i["name"] for i in items}),
            "doctors_visited": visited,
            "doctors_not_visited": len(items) - visited,
            "total_visits": visits,
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        db = ctx["db"]
        first, last = ctx["period"]
        people = report_people(db, filters, ctx.get("user_ids"))
        cities = id_values(filters.get("cities"))
        districts = id_values(filters.get("districts"))
        city_names = db.execute(select(City.name).where(City.id.in_(cities))).scalars().all() if cities else []
        district_names = (db.execute(select(District.name).where(District.id.in_(districts))).scalars().all()
                          if districts else [])
        return [
            ("EMP. NAME", selection_label(db, filters, people)),
            ("DIVISION", ""),
            ("FROM DATE", fmt_date(first)),
            ("TO DATE", fmt_date(last)),
            ("FILTERS", str(filters.get("doctor_status") or "ACTIVE").upper()),
            ("Status", ""),
            ("CITY", ", ".join(city_names) or "ALL"),
            ("DISTRICT", ", ".join(district_names) or "ALL"),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(MrDoctorWiseMonthlySummaryReport)
