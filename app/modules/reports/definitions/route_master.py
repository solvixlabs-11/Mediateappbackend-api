"""MR Wise Route Master Report (ERP reference: MR_Wise_Route_Master.xlsx).

One row per employee for the selected month, evaluated as of the month's last day (today for the current month),
from the history of the current sources of truth:
* route (cities / areas): ``employee_area_assignments`` active on that day;
* doctors / chemists / stockists: ``customer_assignments`` active on that day;
* Missing<X>: assigned customers whose area is not one of the employee's route areas (or who have no area), so
  they are not mapped to the employee's route;
* territory and designation: the active territory mapping; Manager: the open Manager-MR link.
A grand TOTAL row sums every count column. Financial years were removed from the product: the period is a month.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import UTC, datetime, time
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.customers.models import Chemist, CustomerAssignment, Doctor, Stockist
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.masters.models import Area, City
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions._tp_common import manager_names
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    MONTH_FILTER,
    PEOPLE_FILTERS,
    YEAR_FILTER,
    report_people,
    selection_label,
    territories_of,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import IST, designations_for, ist_dates

COUNTS = [
    ("total_cities", "TotalCities"), ("total_areas", "TotalAreas"), ("total_doctors", "TotalDoctors"),
    ("total_chemist", "TotalChemist"), ("total_stockist", "TotalStockist"), ("missing_doctors", "MissingDoctors"),
    ("missing_chemist", "MissingChemist"), ("missing_stockist", "MissingStockist"),
]
CUSTOMER_MODELS = {"DOCTOR": (Doctor, "doctor_id"), "CHEMIST": (Chemist, "chemist_id"),
                   "STOCKIST": (Stockist, "stockist_id")}


def _utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC).replace(tzinfo=None)


class RouteMasterReport(BaseReport):
    key = "route_master"
    title = "MR Wise Route Master Report"
    group = "Doctor & Customer"
    description = ("Per employee: route cities and areas, assigned doctors, chemists and stockists, and assigned "
                   "customers missing from the route, with a grand total.")
    landscape = True
    erp_layout = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    # optional: without a month the report is "as of today"
    filter_fields = [{**MONTH_FILTER, "required": False}, {**YEAR_FILTER, "required": False}, *PEOPLE_FILTERS]
    footer = ("As of the month's last day (today for the current month). Route = the employee's assigned working "
              "areas. Missing = assigned customers whose area is not on the employee's route or who have no area.")

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="user_name", label="UserName", type="string"),
            ReportColumn(key="territory_name", label="TerritoryName", type="string"),
            ReportColumn(key="designation", label="Designation", type="string", align="center"),
            *[ReportColumn(key=k, label=label, type="number", align="right") for k, label in COUNTS],
            ReportColumn(key="manager", label="Manager", type="string"),
            ReportColumn(key="route_areas", label="Route Areas", type="string"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        if not first or not last:
            today = ist_today()
            first, last = today.replace(day=1), today.replace(day=calendar.monthrange(today.year, today.month)[1])
        moment = _utc(datetime.combine(min(max(min(last, ist_today()), first), last), time.max, tzinfo=IST))
        people = report_people(db, filters, user_ids)
        ids = [u.id for u in people] or [0]

        route: dict[int, dict[int, tuple[str, str, int]]] = defaultdict(dict)
        for emp, area_id, area, city_id, city in db.execute(
            select(EmployeeAreaAssignment.employee_id, Area.id, Area.name, City.id, City.name)
            .join(Area, Area.id == EmployeeAreaAssignment.area_id)
            .join(City, City.id == Area.city_id)
            .where(
                EmployeeAreaAssignment.employee_id.in_(ids),
                EmployeeAreaAssignment.assigned_at <= moment,
                or_(EmployeeAreaAssignment.unassigned_at.is_(None), EmployeeAreaAssignment.unassigned_at > moment),
            )
            .order_by(City.name, Area.name)
        ).all():
            route[int(emp)][int(area_id)] = (area, city, int(city_id))

        totals: dict[tuple[int, str], int] = defaultdict(int)
        missing: dict[tuple[int, str], int] = defaultdict(int)
        for ctype, (model, col) in CUSTOMER_MODELS.items():
            fk = getattr(CustomerAssignment, col)
            for emp, area_id in db.execute(
                select(CustomerAssignment.employee_id, model.area_id)
                .join(model, model.id == fk)
                .where(
                    CustomerAssignment.customer_type == ctype,
                    CustomerAssignment.employee_id.in_(ids),
                    CustomerAssignment.assigned_at <= moment,
                    or_(CustomerAssignment.unassigned_at.is_(None), CustomerAssignment.unassigned_at > moment),
                )
            ).all():
                totals[(int(emp), ctype)] += 1
                if not area_id or int(area_id) not in route.get(int(emp), {}):
                    missing[(int(emp), ctype)] += 1

        terr = territories_of(db, ids)
        desig = designations_for(db, ids, with_code=True)
        managers = manager_names(db, ids)
        rows = []
        for u in people:
            areas = route.get(u.id, {})
            role = u.role.code if u.role else ""
            code, _ = desig.get(u.id, (role, role))
            rows.append({
                "user_name": u.full_name,
                "emp_code": u.registration_code or u.employee_code or "",  # row key, not a column
                "territory_name": terr.get(u.id, ("", ""))[0],
                "designation": code or role,
                "total_cities": len({c for _, _, c in areas.values()}),
                "total_areas": len(areas),
                "total_doctors": totals[(u.id, "DOCTOR")],
                "total_chemist": totals[(u.id, "CHEMIST")],
                "total_stockist": totals[(u.id, "STOCKIST")],
                "missing_doctors": missing[(u.id, "DOCTOR")],
                "missing_chemist": missing[(u.id, "CHEMIST")],
                "missing_stockist": missing[(u.id, "STOCKIST")],
                "manager": managers.get(u.id, "") if role == "MR" else "",
                "route_areas": ", ".join(f"{a} ({c})" for a, c, _ in areas.values()),
            })
        return rows

    def total_row(self, items: list[dict[str, Any]], filters: dict[str, Any]) -> dict[str, Any] | None:
        if not items:
            return None
        return {"user_name": "", "territory_name": "", "designation": "TOTAL",
                **{k: sum(int(i.get(k) or 0) for i in items) for k, _ in COUNTS}}

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "employees": len(items),
            "without_route": sum(1 for i in items if not i.get("total_areas")),
            **{k: sum(int(i.get(k) or 0) for i in items) for k, _ in COUNTS},
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        first, _ = ctx["period"]
        first = first or ist_today()
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("SelectedMonth", first.strftime("%B") if first else ""),
            ("Year", first.year if first else ""),
            ("EMP_NAMES", selection_label(ctx["db"], filters, people)),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(RouteMasterReport)
