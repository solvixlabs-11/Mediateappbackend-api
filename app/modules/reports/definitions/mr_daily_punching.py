"""MR Daily Punching Report (ERP reference: MR_DailyPunching.xlsx).

Per employee, two blocks: every punch-in in the period (newest first), then every date of the period (up to today)
with no punch-in (oldest first). Times are IST. TIME SPENT IN FIELD is punch-out minus punch-in and can exceed
24:00:00 when the punch-out was made on a later day.

Remarks: ``attendances.remarks`` holds the punch-in remark, then the punch-out remark on the next line. A punch-out
made the next day carries the system line "Late punch-out: made on ..." - that line is the FORCEFULLY PUNCHED OUT
REASON. The app's default texts ("MR Daily Attendance Punch In/Out") are not shown as remarks.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.attendance.models import Attendance
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    DATE_RANGE_FILTER,
    PEOPLE_FILTERS,
    days_between,
    fmt_date,
    fmt_dt,
    fmt_duration,
    ist,
    report_people,
    selection_label,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates

TYPE_OPTIONS = ["ALL", "PUNCHED_IN", "NOT_PUNCHED_IN", "FORCEFULLY_PUNCHED_OUT", "MISSED_PUNCH_OUT"]
DEFAULT_TEXTS = {"MR Daily Attendance Punch Out", "MR Daily Attendance Punch In", "Day completed",
                 "Started field work"}
LATE_PREFIX = "Late punch-out:"


def split_remarks(remarks: str | None) -> tuple[str, str]:
    """(forced punch-out reason, punch-out remarks) from the stored remarks text."""
    lines = [ln.strip() for ln in (remarks or "").splitlines() if ln.strip()]
    after_punch_in = lines[1:]  # line 1 is the punch-in remark
    forced = [ln for ln in after_punch_in if ln.startswith(LATE_PREFIX)]
    user = [ln for ln in after_punch_in if not ln.startswith(LATE_PREFIX) and ln not in DEFAULT_TEXTS]
    if forced:
        return " ".join(user + forced), ""
    return "", " ".join(user)


class MrDailyPunchingReport(BaseReport):
    key = "mr_daily_punching"
    title = "MR Daily Punching Report"
    group = "Field Activity"
    description = ("Punch-in / punch-out time, place and time spent in field per day, forced (late) punch-outs, "
                   "and every date with no punch-in.")
    landscape = True
    erp_layout = True
    max_range_days = 366
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [
        DATE_RANGE_FILTER, *PEOPLE_FILTERS,
        {"name": "type", "label": "Type", "type": "select", "options": TYPE_OPTIONS, "default": "ALL"},
    ]
    footer = (
        "Block 1: punch-ins (newest first); block 2: dates up to today with no punch-in. Times in IST. "
        "Forcefully punched out = closed through the app's pending punch-out prompt the next day (system note). "
        "Punch-out status: DONE, LATE (made on a later day), MISSED (never made) or OPEN (today)."
    )

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="emp_name", label="EMP. NAME", type="string"),
            ReportColumn(key="not_punched_in_date", label="NOT PUNCHED IN DATE", type="string", align="center"),
            ReportColumn(key="punched_in", label="PUNCHED IN", type="string", align="center"),
            ReportColumn(key="punched_out", label="PUNCHED OUT", type="string", align="center"),
            ReportColumn(key="time_spent", label="TIME SPENT IN FIELD", type="string", align="center"),
            ReportColumn(key="forced_reason", label="FORCEFULLY PUNCHED OUT REASON", type="string"),
            ReportColumn(key="punchout_remarks", label="PUNCHOUT REMARKS", type="string"),
            ReportColumn(key="punch_in_address", label="PUNCH IN ADDRESS", type="string"),
            ReportColumn(key="punch_out_address", label="PUNCH OUT ADDRESS", type="string"),
            ReportColumn(key="punch_out_status", label="PUNCH-OUT STATUS", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        today = ist_today()
        if not first or not last:
            first = last = today
        kind = str(filters.get("type") or "ALL").upper()
        people = report_people(db, filters, user_ids)
        ids = [u.id for u in people]
        by_user: dict[int, dict[date, Attendance]] = defaultdict(dict)
        for a in db.execute(
            select(Attendance).where(Attendance.user_id.in_(ids or [0]), Attendance.date >= first,
                                     Attendance.date <= last, Attendance.check_in_time.isnot(None))
        ).scalars():
            by_user[a.user_id][a.date] = a

        rows: list[dict[str, Any]] = []
        for u in people:
            mine = by_user.get(u.id, {})
            if kind != "NOT_PUNCHED_IN":
                for d in sorted(mine, reverse=True):
                    a = mine[d]
                    forced, remarks = split_remarks(a.remarks)
                    out_local = ist(a.check_out_time)
                    if a.check_out_time is None:
                        status = "OPEN" if d >= today else "MISSED"
                    elif forced or (out_local and out_local.date() > d):
                        status = "LATE"
                    else:
                        status = "DONE"
                    if kind == "FORCEFULLY_PUNCHED_OUT" and not forced:
                        continue
                    if kind == "MISSED_PUNCH_OUT" and status != "MISSED":
                        continue
                    rows.append({
                        "emp_name": u.full_name,
                        "not_punched_in_date": "",
                        "punched_in": fmt_dt(a.check_in_time),
                        "punched_out": fmt_dt(a.check_out_time),
                        "time_spent": fmt_duration(a.check_in_time, a.check_out_time),
                        "forced_reason": forced,
                        "punchout_remarks": remarks,
                        "punch_in_address": a.check_in_address or "",
                        "punch_out_address": a.check_out_address or "",
                        "punch_out_status": status,
                    })
            if kind in ("ALL", "NOT_PUNCHED_IN"):
                for d in days_between(first, min(last, today)):
                    if d not in mine:
                        rows.append({"emp_name": u.full_name, "not_punched_in_date": fmt_date(d), "punched_in": "",
                                     "punched_out": "", "time_spent": "", "forced_reason": "", "punchout_remarks": "",
                                     "punch_in_address": "", "punch_out_address": "", "punch_out_status": ""})
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "punched_in_days": sum(1 for i in items if i.get("punched_in")),
            "not_punched_in_days": sum(1 for i in items if i.get("not_punched_in_date")),
            "forcefully_punched_out": sum(1 for i in items if i.get("forced_reason")),
            "late_punch_outs": sum(1 for i in items if i.get("punch_out_status") == "LATE"),
            "missed_punch_outs": sum(1 for i in items if i.get("punch_out_status") == "MISSED"),
            "employees": len({i["emp_name"] for i in items}),
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        first, last = ctx["period"]
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("FROM DATE", fmt_date(first)),
            ("TO DATE", fmt_date(last)),
            ("EMP. NAMES", selection_label(ctx["db"], filters, people)),
            ("USER DETAIL", ctx["user_detail"]),
            ("TYPE", str(filters.get("type") or "ALL").upper()),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(MrDailyPunchingReport)
