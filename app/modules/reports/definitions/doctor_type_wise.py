"""Doctor Type Wise Report / MR Wise Doctor Type Wise."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timezone import to_ist
from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import visit_conditions


class DoctorTypeWiseReport(BaseReport):
    key = "doctor_type_wise"
    title = "Doctor Type Wise Report / MR Wise Doctor Type Wise"
    group = "Doctor & Customer"
    description = "Visits and coverage by doctor meeting type."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="meeting_type", label="Meeting Type / Window", type="string"),
            ReportColumn(key="total_calls", label="Total Calls", type="number", align="right"),
            ReportColumn(key="share_pct", label="Share %", type="percent", align="right"),
        ]

    footer = "Doctor calls (not deleted) in the period by IST call time: before the morning cut-off hour = MORNING, after = EVENING."

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        cutoff = int(getattr(get_settings(), "VISITS_MORNING_CUTOFF_HOUR", 14))
        visits = db.execute(
            select(DcrVisit).where(*visit_conditions(user_ids, start_utc, end_utc), DcrVisit.customer_type == "DOCTOR")
        ).scalars().all()
        total = len(visits)
        morning = sum(1 for v in visits if v.call_time and to_ist(v.call_time).hour < cutoff)
        rows = []
        for label, cnt in ((f"MORNING (before {cutoff}:00)", morning), (f"EVENING ({cutoff}:00 onwards)", total - morning)):
            rows.append({
                "meeting_type": label,
                "total_calls": cnt,
                "share_pct": f"{round(cnt / total * 100, 1) if total else 0.0}%",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_calls": sum(int(i.get("total_calls", 0)) for i in items),
        }

ReportEngineRegistry.register(DoctorTypeWiseReport)
