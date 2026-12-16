"""Management_Summary_Report."""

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
from app.modules.reports.utils import field_users, visit_conditions
from app.modules.territories.models import Territory, UserTerritoryAssignment


class ManagementSummaryReport(BaseReport):
    key = "management_summary"
    title = "Management_Summary_Report"
    group = "Field Activity"
    description = "Summary numbers per territory or employee for a period."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="territory", label="Territory", type="string"),
            ReportColumn(key="active_mrs", label="Active Reps", type="number", align="right"),
            ReportColumn(key="doctor_base", label="Doctor Base", type="number", align="right"),
            ReportColumn(key="calls_done", label="Total Calls", type="number", align="right"),
            ReportColumn(key="coverage_pct", label="Coverage %", type="percent", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        people = {u.id for u in field_users(db, user_ids)}
        clause = scope_filter(Doctor, scope_for_user_ids(db, user_ids))
        rows = []
        for t in db.execute(select(Territory).where(Territory.is_active == True).order_by(Territory.name)).scalars():  # noqa: E712
            base = select(Doctor.id).where(Doctor.territory_id == t.id, Doctor.is_deleted == False)  # noqa: E712
            doctor_ids = set(db.execute(base if clause is None else base.where(clause)).scalars().all())
            reps = set(db.execute(
                select(UserTerritoryAssignment.user_id).where(
                    UserTerritoryAssignment.territory_id == t.id, UserTerritoryAssignment.unassigned_at.is_(None)
                )
            ).scalars().all()) & people  # only people the caller may see
            if not reps and not doctor_ids:
                continue  # nothing of this territory is in the caller's scope
            visits = db.execute(
                select(DcrVisit).where(*visit_conditions(sorted(reps), start_utc, end_utc))
            ).scalars().all() if reps else []
            seen = {v.doctor_id for v in visits if v.doctor_id in doctor_ids}
            rows.append({
                "territory": t.name,
                "active_mrs": len(reps),
                "doctor_base": len(doctor_ids),
                "calls_done": len(visits),
                "coverage_pct": f"{round(len(seen) / len(doctor_ids) * 100, 1) if doctor_ids else 0.0}%",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_territories": len(items),
            "total_doctor_base": sum(int(i.get("doctor_base", 0)) for i in items),
            "total_calls": sum(int(i.get("calls_done", 0)) for i in items),
        }

ReportEngineRegistry.register(ManagementSummaryReport)
