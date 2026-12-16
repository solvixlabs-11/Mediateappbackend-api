"""MR_Wise_Not_Login_WEB."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import utc_to_ist_str
from app.modules.users.models import User


class MrWiseNotLoginWebReport(BaseReport):
    key = "not_login_web"
    title = "MR_Wise_Not_Login_WEB"
    group = "Field Activity"
    description = "Active MRs and Managers who did not log in during the period (or never logged in)."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee Name", type="string"),
            ReportColumn(key="emp_code", label="Emp Code", type="string", align="center"),
            ReportColumn(key="role", label="Role", type="string", align="center"),
            ReportColumn(key="last_login", label="Last Login (IST)", type="string", align="center"),
            ReportColumn(key="status", label="Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        # Real data: users.last_login_at. Someone is listed when they never logged in, or not since the period began.
        uq = select(User).where(User.is_active == True, User.is_deleted == False)  # noqa: E712
        if user_ids is not None:
            uq = uq.where(User.id.in_(user_ids or [0]))
        since = start_utc
        rows = []
        for u in db.execute(uq).scalars().all():
            role = (u.role.code if u.role else "") or "-"
            if role in ("ADMIN", "ERP ADMIN"):
                continue
            last = u.last_login_at
            if last is not None and last.tzinfo is not None:
                last = last.astimezone(UTC).replace(tzinfo=None)  # compare as naive UTC
            if last is not None and (since is None or last >= since):
                continue  # logged in during the period
            rows.append({
                "employee": u.full_name,
                "emp_code": u.employee_code or "-",
                "role": role,
                "last_login": utc_to_ist_str(last, "%d-%b-%Y %I:%M %p") if last else "Never",
                "status": "NEVER_LOGGED_IN" if last is None else "NOT_LOGGED_IN",
            })
        rows.sort(key=lambda r: (r["last_login"] != "Never", r["employee"]))
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_not_login_count": len(items),
        }

ReportEngineRegistry.register(MrWiseNotLoginWebReport)
