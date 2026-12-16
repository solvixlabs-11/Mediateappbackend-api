"""Area-wise Visit Report: calls in the period grouped by the visited customer's area."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.dcr.models import DcrVisit
from app.modules.masters.models import Area, City, State
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import id_values, visit_conditions

NO_AREA = (None, "-", "-", "No area on customer")


class AreaWiseVisitsReport(BaseReport):
    key = "area_wise_visits"
    title = "Area-wise Visit Report"
    group = "Field Activity"
    description = "Doctor, chemist and stockist calls per area (state > city > area) for the people in your scope."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    extra_filters = frozenset({"states", "cities"})
    footer = "Area = the visited customer's area. Counts visits that are not deleted, made in the period by people in your scope."
    catalog = {
        "sort_order": 11,
        "filter_schema": {
            "fields": [
                {"name": "date_range", "label": "Date Range", "type": "date_range", "required": True},
                {"name": "employees", "label": "Employees", "type": "multi_select", "source": "employees",
                 "helper_text": "By default all are considered as selected"},
                {"name": "states", "label": "States", "type": "multi_select", "source": "states"},
                {"name": "cities", "label": "Cities", "type": "multi_select", "source": "cities", "parent_field": "states"},
            ]
        },
    }

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="state", label="State", type="string"),
            ReportColumn(key="city", label="City", type="string"),
            ReportColumn(key="area", label="Area", type="string"),
            ReportColumn(key="doctor_calls", label="Doctor Calls", type="number", align="right"),
            ReportColumn(key="chemist_calls", label="Chemist Calls", type="number", align="right"),
            ReportColumn(key="stockist_calls", label="Stockist / Hospital Calls", type="number", align="right"),
            ReportColumn(key="total_calls", label="Total Calls", type="number", align="right"),
            ReportColumn(key="customers", label="Customers Visited", type="number", align="right"),
            ReportColumn(key="employees", label="Employees", type="number", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        f = filters if isinstance(filters, dict) else {}
        visits = db.execute(select(DcrVisit).where(*visit_conditions(user_ids, start_utc, end_utc))).scalars().all()

        def area_map(model: Any, ids: set[int]) -> dict[int, int | None]:
            if not ids:
                return {}
            return dict(db.execute(select(model.id, model.area_id).where(model.id.in_(ids))).all())

        doc = area_map(Doctor, {v.doctor_id for v in visits if v.doctor_id})
        chm = area_map(Chemist, {v.chemist_id for v in visits if v.chemist_id})
        stk = area_map(Stockist, {v.stockist_id for v in visits if v.stockist_id})
        hosp = area_map(Hospital, {v.hospital_id for v in visits if v.hospital_id})

        area_ids = {a for m in (doc, chm, stk, hosp) for a in m.values() if a}
        geo: dict[int, tuple[int, str, str, str]] = {}
        if area_ids:
            for area_id, area, city_id, city, state in db.execute(
                select(Area.id, Area.name, City.id, City.name, State.name)
                .join(City, City.id == Area.city_id)
                .join(State, State.id == City.state_id)
                .where(Area.id.in_(area_ids))
            ).all():
                geo[area_id] = (city_id, (state or "").strip(), (city or "").strip(), (area or "").strip())
        state_ids = set(id_values(f.get("states")))
        city_ids = set(id_values(f.get("cities")))
        if state_ids and not city_ids:
            city_ids = set(db.execute(select(City.id).where(City.state_id.in_(state_ids))).scalars().all()) or {0}

        groups: dict[Any, dict[str, Any]] = {}
        for v in visits:
            if v.customer_type == "DOCTOR":
                area_id, cust = doc.get(v.doctor_id), ("D", v.doctor_id)
            elif v.customer_type == "CHEMIST":
                area_id, cust = chm.get(v.chemist_id), ("C", v.chemist_id)
            elif v.customer_type == "STOCKIST":
                area_id, cust = stk.get(v.stockist_id), ("S", v.stockist_id)
            else:
                area_id, cust = hosp.get(v.hospital_id), ("H", v.hospital_id)
            city_id, state, city, area = geo.get(area_id, NO_AREA) if area_id else NO_AREA
            if city_ids and city_id not in city_ids:
                continue
            g = groups.setdefault(area_id, {"state": state, "city": city, "area": area, "doctor_calls": 0,
                                            "chemist_calls": 0, "stockist_calls": 0, "total_calls": 0,
                                            "_customers": set(), "_people": set()})
            key = {"DOCTOR": "doctor_calls", "CHEMIST": "chemist_calls"}.get(v.customer_type, "stockist_calls")
            g[key] += 1
            g["total_calls"] += 1
            g["_customers"].add(cust)
            g["_people"].add(v.user_id)

        rows = []
        for g in groups.values():
            g["customers"] = len(g.pop("_customers"))
            g["employees"] = len(g.pop("_people"))
            rows.append(g)
        rows.sort(key=lambda r: (r["state"], r["city"], r["area"]))
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "areas": len(items),
            "total_calls": sum(i["total_calls"] for i in items),
            "doctor_calls": sum(i["doctor_calls"] for i in items),
            "chemist_calls": sum(i["chemist_calls"] for i in items),
            "stockist_calls": sum(i["stockist_calls"] for i in items),
        }


ReportEngineRegistry.register(AreaWiseVisitsReport)
