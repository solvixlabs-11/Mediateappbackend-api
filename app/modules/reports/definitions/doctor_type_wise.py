"""MR Wise Doctor Type Wise Visits Report (ERP reference: MR_Wise_DocType_Wise_Visits.xlsx).

One row per doctor type = every active Specialization master entry (owner decision 2026-12-18), shown even with 0
visits, consolidated over the selected employees. A visited doctor whose specialization is not an active master
entry gets its own row (so no visit is dropped), and doctors without one are counted under UNSPECIFIED.

TotalDocVisits = listed doctor visits (doctor assigned to the visiting employee at the call time);
TotalNewDocVisits = non-listed doctor visits. A TOTAL row closes the table.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import Doctor
from app.modules.masters.models import Specialization
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    DATE_RANGE_FILTER,
    LISTED_RULE,
    PEOPLE_FILTERS,
    VISIT_RULE,
    ListedIndex,
    counted_visits,
    fmt_date,
    report_people,
    selection_label,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates

UNSPECIFIED = "UNSPECIFIED"


def _norm(text: str | None) -> str:
    return " ".join((text or "").split()).upper()


class DoctorTypeWiseReport(BaseReport):
    key = "doctor_type_wise"
    title = "MR Wise Doctor Type Wise Visits Report"
    group = "Doctor & Customer"
    description = "Listed and non-listed doctor visits per doctor type (speciality) for the selected employees."
    landscape = False
    erp_layout = True
    max_range_days = 366
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [DATE_RANGE_FILTER, *PEOPLE_FILTERS]
    footer = (f"Doctor type = the doctor's specialization (Specialization master). {LISTED_RULE} {VISIT_RULE}")

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="doc_type", label="DocType", type="string"),
            ReportColumn(key="total_doc_visits", label="TotalDocVisits", type="number", align="right"),
            ReportColumn(key="total_new_doc_visits", label="TotalNewDocVisits", type="number", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        order: dict[str, str] = {}
        for sp in db.execute(
            select(Specialization).where(Specialization.is_active == True, Specialization.is_deleted == False)  # noqa: E712
            .order_by(Specialization.sort_order, Specialization.name)
        ).scalars():
            order.setdefault(_norm(sp.name), sp.name.strip())
        listed_n: dict[str, int] = defaultdict(int)
        new_n: dict[str, int] = defaultdict(int)
        if first and last:
            people = report_people(db, filters, user_ids)
            visits = [v for v in counted_visits(db, [u.id for u in people], first, last)
                      if v.customer_type == "DOCTOR"]
            listed = ListedIndex(db, visits)
            specs = dict(db.execute(select(Doctor.id, Doctor.specialization).where(
                Doctor.id.in_({v.doctor_id for v in visits if v.doctor_id} or {0}))).all())
            extra: dict[str, str] = {}
            for v in visits:
                raw = specs.get(v.doctor_id)
                key = _norm(raw) or UNSPECIFIED
                if key not in order and key != UNSPECIFIED:
                    extra.setdefault(key, (raw or "").strip())
                (listed_n if listed.listed(v) else new_n)[key] += 1
            for key in sorted(extra):
                order[key] = extra[key]
            if listed_n.get(UNSPECIFIED) or new_n.get(UNSPECIFIED):
                order[UNSPECIFIED] = UNSPECIFIED
        return [{"doc_type": label, "total_doc_visits": listed_n.get(key, 0),
                 "total_new_doc_visits": new_n.get(key, 0)} for key, label in order.items()]

    def total_row(self, items: list[dict[str, Any]], filters: dict[str, Any]) -> dict[str, Any] | None:
        return {"doc_type": "TOTAL",
                "total_doc_visits": sum(int(i["total_doc_visits"]) for i in items),
                "total_new_doc_visits": sum(int(i["total_new_doc_visits"]) for i in items)} if items else None

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        listed = sum(int(i["total_doc_visits"]) for i in items)
        new = sum(int(i["total_new_doc_visits"]) for i in items)
        return {
            "doctor_types": len(items),
            "types_visited": sum(1 for i in items if i["total_doc_visits"] or i["total_new_doc_visits"]),
            "listed_doctor_visits": listed,
            "non_listed_doctor_visits": new,
            "total_doctor_visits": listed + new,
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        first, last = ctx["period"]
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("FROM Date", fmt_date(first)),
            ("TO DATE", fmt_date(last)),
            ("EMP. NAMES", selection_label(ctx["db"], filters, people)),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(DoctorTypeWiseReport)
