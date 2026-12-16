"""Daily Call Report (MR Wise Call Summary) / Daily Work Report."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import utc_to_ist_time, visit_conditions
from app.modules.users.models import User


class DailyCallReport(BaseReport):
    key = "daily_call_report"
    title = "Daily Call Report (MR Wise Call Summary) / Daily Work Report"
    group = "Field Activity"
    description = "Calls per day: doctor, chemist and stockist calls, first and last call time, hours in the field."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    extra_filters = frozenset({"status"})

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="date", label="Date", type="date", align="center"),
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="role", label="Role", type="string", align="center"),
            ReportColumn(key="doctor_calls", label="Doctor Calls", type="number", align="right"),
            ReportColumn(key="chemist_calls", label="Chemist Calls", type="number", align="right"),
            ReportColumn(key="stockist_calls", label="Stockist / Hospital Calls", type="number", align="right"),
            ReportColumn(key="total_calls", label="Total Calls", type="number", align="right"),
            ReportColumn(key="first_call", label="First Call (IST)", type="string", align="center"),
            ReportColumn(key="last_call", label="Last Call (IST)", type="string", align="center"),
            ReportColumn(key="field_hours", label="Hours (first to last call)", type="number", align="right"),
            ReportColumn(key="status", label="Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        f_dict = filters if isinstance(filters, dict) else (filters.__dict__ if hasattr(filters, "__dict__") else {})
        q = select(DcrVisit).where(*visit_conditions(user_ids, start_utc, end_utc))
        status = str(f_dict.get("status") or "ALL").upper()
        if status != "ALL":
            q = q.where(DcrVisit.status == status)

        grouped: dict[tuple[date, int], list[DcrVisit]] = {}
        for v in db.execute(q).scalars().all():
            grouped.setdefault((v.dcr_date, v.user_id), []).append(v)
        users = {
            u.id: u for u in db.execute(select(User).where(User.id.in_({k[1] for k in grouped} or {0}))).scalars().all()
        }

        rows = []
        for (d_date, u_id), day_visits in sorted(grouped.items(), key=lambda x: (x[0][0], x[0][1]), reverse=True):
            user = users.get(u_id)
            times = sorted(v.call_time for v in day_visits if v.call_time)
            statuses = {v.status or "-" for v in day_visits}
            rows.append({
                "date": d_date.isoformat(),
                "employee": user.full_name if user else f"User #{u_id}",
                "role": (user.role.code if user and user.role else "-"),
                "doctor_calls": sum(1 for v in day_visits if v.customer_type == "DOCTOR"),
                "chemist_calls": sum(1 for v in day_visits if v.customer_type == "CHEMIST"),
                "stockist_calls": sum(1 for v in day_visits if v.customer_type in ("STOCKIST", "HOSPITAL")),
                "total_calls": len(day_visits),
                "first_call": utc_to_ist_time(times[0]) if times else "-",
                "last_call": utc_to_ist_time(times[-1]) if times else "-",
                "field_hours": round((times[-1] - times[0]).total_seconds() / 3600.0, 1) if len(times) > 1 else 0.0,
                "status": statuses.pop() if len(statuses) == 1 else "MIXED",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        total_calls = sum(int(i.get("total_calls", 0)) for i in items)
        total_docs = sum(int(i.get("doctor_calls", 0)) for i in items)
        total_chms = sum(int(i.get("chemist_calls", 0)) for i in items)
        avg_calls = round(total_calls / len(items), 1) if items else 0.0
        return {
            "total_records": len(items),
            "total_calls": total_calls,
            "total_doctor_calls": total_docs,
            "total_chemist_calls": total_chms,
            "avg_calls_per_day": avg_calls,
        }

ReportEngineRegistry.register(DailyCallReport)
