"""MR_Designation_Wise_Visits_Analysis."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import designations_for, field_users, visit_conditions


class MrDesignationWiseVisitsAnalysisReport(BaseReport):
    key = "designation_visits_analysis"
    title = "MR_Designation_Wise_Visits_Analysis"
    group = "Field Activity"
    description = "Visits grouped by designation (from the territory mapping) for the people in your scope."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="designation", label="Designation", type="string"),
            ReportColumn(key="reps_count", label="Total Field Force", type="number", align="right"),
            ReportColumn(key="total_visits", label="Total Calls", type="number", align="right"),
            ReportColumn(key="avg_calls_per_rep", label="Calls / Representative", type="number", align="right"),
            ReportColumn(key="verified_pct", label="Verified %", type="percent", align="right"),
        ]

    extra_filters = frozenset({"designations"})

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        f = filters if isinstance(filters, dict) else {}
        users = field_users(db, user_ids)
        desig = designations_for(db, [u.id for u in users], with_code=True)
        wanted = {str(d).strip().upper() for d in (f.get("designations") or []) if str(d).strip()}
        groups: dict[str, list[int]] = {}
        for u in users:
            code, name = desig.get(u.id, ("", ""))
            if wanted and not ({code.upper(), name.upper()} & wanted):
                continue
            name = name or f"No designation ({u.role.code if u.role else '-'})"
            groups.setdefault(name, []).append(u.id)
        rows = []
        for name, ids in sorted(groups.items()):
            visits = db.execute(
                select(DcrVisit).where(DcrVisit.user_id.in_(ids), *visit_conditions(None, start_utc, end_utc))
            ).scalars().all()
            ver = sum(1 for v in visits if v.is_geofence_verified)
            rows.append({
                "designation": name,
                "reps_count": len(ids),
                "total_visits": len(visits),
                "avg_calls_per_rep": round(len(visits) / len(ids), 1),
                "verified_pct": f"{round(ver / len(visits) * 100, 1) if visits else 0.0}%",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_designations": len(items),
            "total_field_force": sum(int(i.get("reps_count", 0)) for i in items),
            "total_calls": sum(int(i.get("total_visits", 0)) for i in items),
        }

ReportEngineRegistry.register(MrDesignationWiseVisitsAnalysisReport)
