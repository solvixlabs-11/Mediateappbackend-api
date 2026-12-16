"""Coverage: customers assigned to each employee against those actually visited in the month.

Assigned = current ``customer_assignments`` (doctors, chemists, stockists). Inactive or deleted customers are NOT
counted. Seen = an assigned customer with at least one counted visit in the month. Read-only.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.customers.models import Chemist, CustomerAssignment, Doctor, Stockist
from app.modules.reports.base import BaseReport
from app.modules.reports.definitions._tp_common import (
    VISIT_RULE,
    as_dict,
    employees_in_scope,
    month_bounds,
    pct,
    visits_in_range,
)
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn

TYPES = (("DOCTOR", "doctors", Doctor, "doctor_id"), ("CHEMIST", "chemists", Chemist, "chemist_id"),
         ("STOCKIST", "stockists", Stockist, "stockist_id"))


class MrWiseVisitDetailReport(BaseReport):
    key = "mr_wise_visit_detail"
    extra_filters = frozenset({'filter'})
    title = "MR Wise Visit Detail"
    group = "Field Activity"
    description = "Customers assigned to each employee against those visited in the month; shows who was missed."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER"]
    footer = (f"Assigned = current customer assignments; inactive or deleted customers are not counted. {VISIT_RULE} "
              "Coverage % = assigned customers seen at least once / assigned customers.")

    def get_columns(self) -> list[ReportColumn]:
        cols = [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Reg. Code", type="string", align="center"),
        ]
        for _, label, _, _ in TYPES:
            cols.append(ReportColumn(key=f"{label}_assigned", label=f"{label.title()} Assigned", type="number", align="right"))
            cols.append(ReportColumn(key=f"{label}_seen", label=f"{label.title()} Seen", type="number", align="right"))
        cols += [
            ReportColumn(key="assigned", label="Total Assigned", type="number", align="right"),
            ReportColumn(key="seen", label="Total Seen", type="number", align="right"),
            ReportColumn(key="missed", label="Missed", type="number", align="right"),
            ReportColumn(key="coverage", label="Coverage %", type="string", align="right"),
        ]
        return cols

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        filters = as_dict(filters)
        start, end = month_bounds(filters)
        users = employees_in_scope(db, filters, user_ids)
        ids = [u.id for u in users]

        assigned: dict[tuple[int, str], set[int]] = defaultdict(set)
        for ctype, _, model, col in TYPES:
            ref = getattr(CustomerAssignment, col)
            rows = (
                db.query(CustomerAssignment.employee_id, ref)
                .join(model, model.id == ref)
                .filter(
                    CustomerAssignment.employee_id.in_(ids or [0]), CustomerAssignment.is_active == True,  # noqa: E712
                    CustomerAssignment.customer_type == ctype,
                    model.is_active == True, model.is_deleted == False,  # noqa: E712
                )
                .all()
            )
            for emp, cust in rows:
                assigned[(emp, ctype)].add(cust)

        seen: dict[tuple[int, str], set[int]] = defaultdict(set)
        for v in visits_in_range(db, ids, start, end):
            for ctype, _, _, col in TYPES:
                cust = getattr(v, col)
                if v.customer_type == ctype and cust and cust in assigned[(v.user_id, ctype)]:
                    seen[(v.user_id, ctype)].add(cust)

        out: list[dict[str, Any]] = []
        for u in users:
            row: dict[str, Any] = {"employee": u.full_name, "emp_code": u.registration_code or u.employee_code}
            total_a = total_s = 0
            for ctype, label, _, _ in TYPES:
                a, s = len(assigned[(u.id, ctype)]), len(seen[(u.id, ctype)])
                row[f"{label}_assigned"], row[f"{label}_seen"] = a, s
                total_a += a
                total_s += s
            row.update(assigned=total_a, seen=total_s, missed=total_a - total_s, coverage=pct(total_s, total_a))
            out.append(row)
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        a, s = sum(i["assigned"] for i in items), sum(i["seen"] for i in items)
        return {"total_employees": len(items), "assigned_customers": a, "seen_customers": s,
                "missed_customers": a - s, "overall_coverage": pct(s, a)}


ReportEngineRegistry.register(MrWiseVisitDetailReport)
