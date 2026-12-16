"""Visit Analysis (employee tracker)."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import designations_for, field_users, visit_conditions

CALL_TARGET = 12  # calls per day, the same target the dashboards use


class VisitAnalysisReport(BaseReport):
    key = "visit_analysis"
    title = "Visit Analysis (employee tracker)"
    group = "Specialty & Corporate"
    description = "Per employee visit analysis and field engagement tracker."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Emp Code", type="string", align="center"),
            ReportColumn(key="designation", label="Designation", type="string"),
            ReportColumn(key="calls_done", label="Total Calls", type="number", align="right"),
            ReportColumn(key="verified_calls", label="Verified Calls", type="number", align="right"),
            ReportColumn(key="verified_pct", label="Verified %", type="percent", align="right"),
            ReportColumn(key="productivity_index", label="Productivity Index", type="string", align="center"),
        ]

    footer = (
        "Visits not deleted, by DCR date in the period. Productivity = average calls per field day against the "
        "daily target of 12 calls: HIGH at or above target, MEDIUM at half or more, LOW below half."
    )

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        users = field_users(db, user_ids)
        desig = designations_for(db, [u.id for u in users])
        rows = []
        for u in users:
            visits = db.execute(
                select(DcrVisit).where(DcrVisit.user_id == u.id, *visit_conditions(None, start_utc, end_utc))
            ).scalars().all()
            tot = len(visits)
            ver = sum(1 for v in visits if v.is_geofence_verified)
            days = len({v.dcr_date for v in visits})
            per_day = tot / days if days else 0.0
            idx = "HIGH" if per_day >= CALL_TARGET else ("MEDIUM" if per_day >= CALL_TARGET / 2 else "LOW")
            rows.append({
                "employee": u.full_name,
                "emp_code": u.registration_code or u.employee_code or "-",
                "designation": desig.get(u.id) or (u.role.code if u.role else "-"),
                "calls_done": tot,
                "verified_calls": ver,
                "verified_pct": f"{round(ver / tot * 100, 1) if tot else 0.0}%",
                "productivity_index": idx if tot else "NO_CALLS",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_employees_tracked": len(items),
            "total_calls_analyzed": sum(int(i.get("calls_done", 0)) for i in items),
        }

ReportEngineRegistry.register(VisitAnalysisReport)
