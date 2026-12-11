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
        territories = db.execute(select(Territory).where(Territory.is_active == True)).scalars().all()
        # The doctor base counts only doctors the caller may see (a Manager never counts another team's doctors)
        clause = scope_filter(Doctor, scope_for_user_ids(db, user_ids))
        rows = []
        for t in territories:
            base = select(Doctor).where(Doctor.territory_id == t.id, Doctor.is_deleted == False)  # noqa: E712
            doc_cnt = len(db.execute(base if clause is None else base.where(clause)).scalars().all())
            rep_ids = db.execute(
                select(UserTerritoryAssignment.user_id).where(
                    UserTerritoryAssignment.territory_id == t.id,
                    UserTerritoryAssignment.unassigned_at.is_(None),
                )
            ).scalars().all()
            rep_cnt = len(set(rep_ids))
            visits_q = select(DcrVisit)
            if rep_ids:
                visits_q = visits_q.where(DcrVisit.user_id.in_(rep_ids))
            else:
                visits_q = visits_q.where(DcrVisit.id == -1)
            if start_utc and end_utc:
                visits_q = visits_q.where(DcrVisit.call_time >= start_utc, DcrVisit.call_time <= end_utc)
            visits = db.execute(visits_q).scalars().all()
            unique_docs = len({v.doctor_id for v in visits if v.doctor_id})
            cov_pct = round((unique_docs / doc_cnt) * 100.0, 1) if doc_cnt else 0.0

            rows.append({
                "territory": t.name,
                "active_mrs": rep_cnt,
                "doctor_base": doc_cnt,
                "calls_done": len(visits),
                "coverage_pct": f"{cov_pct}%",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_territories": len(items),
            "total_doctor_base": sum(int(i.get("doctor_base", 0)) for i in items),
            "total_calls": sum(int(i.get("calls_done", 0)) for i in items),
        }

ReportEngineRegistry.register(ManagementSummaryReport)
