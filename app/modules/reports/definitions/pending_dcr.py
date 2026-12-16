"""Pending DCR Details."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import format_ist
from app.modules.attendance.models import Attendance
from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import field_users, ist_dates, visit_conditions


class PendingDcrReport(BaseReport):
    key = "pending_dcr"
    title = "Pending DCR Details"
    group = "Field Activity"
    description = "Days with a punch-in but no visit (DCR call) recorded."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="date", label="Date", type="date", align="center"),
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="checkin_time", label="Punch-in Time", type="string", align="center"),
            ReportColumn(key="visits_submitted", label="DCR Calls Logged", type="number", align="right"),
            ReportColumn(key="status", label="Compliance Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        users = {u.id: u for u in field_users(db, user_ids)}
        first, last = ist_dates(start_utc, end_utc)
        att_q = select(Attendance).where(Attendance.user_id.in_(list(users) or [0]), Attendance.check_in_time.isnot(None))
        if first and last:
            att_q = att_q.where(Attendance.date >= first, Attendance.date <= last)
        records = db.execute(att_q.order_by(Attendance.date.desc())).scalars().all()
        calls: dict[tuple[int, Any], int] = {}
        for uid, day in db.execute(
            select(DcrVisit.user_id, DcrVisit.dcr_date).where(*visit_conditions(list(users) or [0], start_utc, end_utc))
        ).all():
            calls[(uid, day)] = calls.get((uid, day), 0) + 1
        rows = []
        for r in records:
            n = calls.get((r.user_id, r.date), 0)
            rows.append({
                "date": r.date.isoformat(),
                "employee": users[r.user_id].full_name,
                "checkin_time": format_ist(r.check_in_time, "%I:%M %p"),
                "visits_submitted": n,
                "status": "COMPLIANT" if n else "PENDING_DCR",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        pending_c = sum(1 for i in items if i.get("status") == "PENDING_DCR")
        return {
            "total_checkin_days": len(items),
            "pending_dcr_days": pending_c,
            "compliance_rate": f"{round(((len(items) - pending_c) / len(items)) * 100, 1) if items else 100}%",
        }

ReportEngineRegistry.register(PendingDcrReport)
