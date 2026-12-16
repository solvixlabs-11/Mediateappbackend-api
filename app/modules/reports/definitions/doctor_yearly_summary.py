"""MR_DoctorWise_Yearly_Summary."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import Doctor
from app.modules.customers.scope import scope_filter, scope_for_user_ids
from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import visit_conditions


class MrDoctorWiseYearlySummaryReport(BaseReport):
    key = "doctor_yearly_summary"
    title = "MR_DoctorWise_Yearly_Summary"
    group = "Doctor & Customer"
    description = "Doctor x month visit counts for a financial year."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="doctor", label="Doctor Name", type="string"),
            ReportColumn(key="speciality", label="Speciality", type="string"),
            ReportColumn(key="category", label="Category", type="string", align="center"),
            ReportColumn(key="q1", label="Q1 Visits", type="number", align="right"),
            ReportColumn(key="q2", label="Q2 Visits", type="number", align="right"),
            ReportColumn(key="q3", label="Q3 Visits", type="number", align="right"),
            ReportColumn(key="q4", label="Q4 Visits", type="number", align="right"),
            ReportColumn(key="annual_total", label="Annual Total", type="number", align="right"),
        ]

    footer = "Calls (not deleted) per doctor by DCR date, in calendar quarters of the selected year (Q1 = Jan-Mar)."

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        stmt = select(Doctor).where(Doctor.is_deleted == False)  # noqa: E712
        clause = scope_filter(Doctor, scope_for_user_ids(db, user_ids))
        docs = db.execute(stmt if clause is None else stmt.where(clause)).scalars().all()
        quarters: dict[int, list[int]] = {}
        for doctor_id, day in db.execute(
            select(DcrVisit.doctor_id, DcrVisit.dcr_date).where(
                *visit_conditions(user_ids, start_utc, end_utc), DcrVisit.doctor_id.in_([d.id for d in docs] or [0])
            )
        ).all():
            quarters.setdefault(doctor_id, [0, 0, 0, 0])[(day.month - 1) // 3] += 1
        rows = []
        for d in docs:
            q = quarters.get(d.id, [0, 0, 0, 0])
            rows.append({
                "doctor": d.full_name,
                "speciality": d.specialization or "-",
                "category": d.category or "-",
                "q1": q[0], "q2": q[1], "q3": q[2], "q4": q[3],
                "annual_total": sum(q),
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_doctors": len(items),
            "annual_calls": sum(int(i.get("annual_total", 0)) for i in items),
        }

ReportEngineRegistry.register(MrDoctorWiseYearlySummaryReport)
