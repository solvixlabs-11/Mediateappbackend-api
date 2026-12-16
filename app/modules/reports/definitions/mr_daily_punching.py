"""MR_DailyPunching."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import format_ist, ist_today, to_ist
from app.modules.attendance.models import Attendance
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates
from app.modules.users.models import User


class MrDailyPunchingReport(BaseReport):
    key = "mr_daily_punching"
    title = "MR_DailyPunching"
    group = "Field Activity"
    description = "Punch in and punch out time and place per day."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    footer = "One row per punch-in day (IST) in the period. Punch-out: DONE, LATE (made the next day) or MISSED."

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="date", label="Date", type="date", align="center"),
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="punch_in", label="Punch-in Time & Place", type="string"),
            ReportColumn(key="punch_out", label="Punch-out Time & Place", type="string"),
            ReportColumn(key="hours", label="Hours", type="number", align="right"),
            ReportColumn(key="punch_out_status", label="Punch-out", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        q = select(Attendance).where(Attendance.check_in_time.isnot(None))
        if user_ids is not None:
            q = q.where(Attendance.user_id.in_(user_ids or [0]))
        first, last = ist_dates(start_utc, end_utc)
        if first and last:
            q = q.where(Attendance.date >= first, Attendance.date <= last)
        records = db.execute(q.order_by(Attendance.date.desc())).scalars().all()
        users = {u.id: u for u in db.execute(select(User).where(User.id.in_({r.user_id for r in records} or {0}))).scalars()}
        today = ist_today()
        rows = []
        for r in records:
            u = users.get(r.user_id)
            place_in = f" ({r.check_in_address})" if r.check_in_address else ""
            place_out = f" ({r.check_out_address})" if r.check_out_address else ""
            if r.check_out_time is None:
                out_status = "MISSED" if r.date < today else "OPEN"
            elif to_ist(r.check_out_time).date() > r.date:
                out_status = "LATE"
            else:
                out_status = "DONE"
            rows.append({
                "date": r.date.isoformat(),
                "employee": u.full_name if u else f"User #{r.user_id}",
                "punch_in": f"{format_ist(r.check_in_time, '%I:%M %p')}{place_in}",
                "punch_out": f"{format_ist(r.check_out_time, '%I:%M %p')}{place_out}" if r.check_out_time else "-",
                "hours": round(r.total_work_minutes / 60.0, 1) if r.total_work_minutes is not None else None,
                "punch_out_status": out_status,
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        hours = [i["hours"] for i in items if i.get("hours") is not None]
        return {
            "total_punch_ins": len(items),
            "punch_outs_done": sum(1 for i in items if i.get("punch_out_status") == "DONE"),
            "late_punch_outs": sum(1 for i in items if i.get("punch_out_status") == "LATE"),
            "missed_punch_outs": sum(1 for i in items if i.get("punch_out_status") == "MISSED"),
            "average_working_hours": round(sum(hours) / len(hours), 1) if hours else 0.0,
        }

ReportEngineRegistry.register(MrDailyPunchingReport)
