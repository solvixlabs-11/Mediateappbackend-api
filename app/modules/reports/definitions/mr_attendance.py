"""MR_Wise_Attendence_Report."""

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import ist_today, to_ist
from app.modules.attendance.models import Attendance
from app.modules.leaves.models import LeaveRequest
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.tourplan.calendar_rules import holidays_for, weekly_off_dates
from app.modules.users.models import Role, User


class MrWiseAttendanceReport(BaseReport):
    key = "mr_attendance"
    title = "MR_Wise_Attendence_Report"
    group = "Field Activity"
    description = "Per employee for the period: working days, present, absent, leave, weekly offs, holidays, missed punch-outs."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    footer = (
        "Working days exclude weekly offs and holidays and count only days up to today. Present = a punch-in that "
        "day (also on an off day); Leave = approved leave on a working day; Absent = other working days."
    )

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Emp Code", type="string", align="center"),
            ReportColumn(key="role", label="Role", type="string", align="center"),
            ReportColumn(key="working_days", label="Working Days", type="number", align="right"),
            ReportColumn(key="present_days", label="Present (P)", type="number", align="right"),
            ReportColumn(key="absent_days", label="Absent (A)", type="number", align="right"),
            ReportColumn(key="leave_days", label="Leave (L)", type="number", align="right"),
            ReportColumn(key="weekly_offs", label="Weekly Off (W)", type="number", align="right"),
            ReportColumn(key="holidays", label="Holidays (H)", type="number", align="right"),
            ReportColumn(key="missed_punch_outs", label="Missed Punch-outs", type="number", align="right"),
            ReportColumn(key="attendance_pct", label="Attendance %", type="percent", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        today = ist_today()
        first = to_ist(start_utc).date() if start_utc else today.replace(day=1)
        last = min(to_ist(end_utc).date() if end_utc else today, today)
        days = [first + timedelta(days=i) for i in range((last - first).days + 1)] if last >= first else []

        uq = (
            select(User).join(Role, Role.id == User.role_id)
            .where(User.is_active == True, User.is_deleted == False, Role.code.in_(("MR", "MANAGER")))  # noqa: E712
        )
        if user_ids is not None:
            uq = uq.where(User.id.in_(user_ids or [0]))
        users = db.execute(uq.order_by(User.full_name)).scalars().all()
        ids = [u.id for u in users] or [0]

        punches: dict[int, dict[date, Attendance]] = {}
        for a in db.execute(
            select(Attendance).where(Attendance.user_id.in_(ids), Attendance.date >= first, Attendance.date <= last)
        ).scalars():
            if a.check_in_time:
                punches.setdefault(a.user_id, {})[a.date] = a
        leaves: dict[int, list[LeaveRequest]] = {}
        for lv in db.execute(
            select(LeaveRequest).where(
                LeaveRequest.user_id.in_(ids), LeaveRequest.status == "APPROVED",
                LeaveRequest.start_date <= last, LeaveRequest.end_date >= first,
            )
        ).scalars():
            leaves.setdefault(lv.user_id, []).append(lv)
        months = sorted({(d.year, d.month) for d in days})
        offs = set().union(*(weekly_off_dates(db, y, m) for y, m in months)) if months else set()

        rows = []
        for u in users:
            hols: set[date] = set()
            for y, m in months:
                hols |= set(holidays_for(db, u.id, y, m))
            mine = punches.get(u.id, {})
            p = a_cnt = lv_cnt = w = h = 0
            for d in days:
                if d in mine:
                    p += 1
                elif d in offs:
                    w += 1
                elif d in hols:
                    h += 1
                elif any(lv.start_date <= d <= lv.end_date for lv in leaves.get(u.id, [])):
                    lv_cnt += 1
                else:
                    a_cnt += 1
            working = sum(1 for d in days if d not in offs and d not in hols)
            missed = sum(1 for d, a in mine.items() if a.check_out_time is None and d < today)
            rows.append({
                "employee": u.full_name,
                "emp_code": u.employee_code or "-",
                "role": u.role.code if u.role else "-",
                "working_days": working,
                "present_days": p,
                "absent_days": a_cnt,
                "leave_days": lv_cnt,
                "weekly_offs": w,
                "holidays": h,
                "missed_punch_outs": missed,
                "attendance_pct": f"{round(p / working * 100, 1) if working else 0.0}%",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_employees": len(items),
            "total_present_days": sum(int(i.get("present_days", 0)) for i in items),
            "total_absent_days": sum(int(i.get("absent_days", 0)) for i in items),
            "total_leave_days": sum(int(i.get("leave_days", 0)) for i in items),
            "total_missed_punch_outs": sum(int(i.get("missed_punch_outs", 0)) for i in items),
        }


ReportEngineRegistry.register(MrWiseAttendanceReport)
