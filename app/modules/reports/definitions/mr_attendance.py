"""MR Wise Attendance Report (ERP reference: MR_Wise_Attendence_Report.xlsx).

One row per employee for a calendar month: 11 summary columns, then one column per date with the day's code.

Each elapsed day (up to today) falls in exactly one bucket, in this order:
* reporting  - at least one counted DCR visit: "<n> D, <n> NDV, <n> C, <n> NCV, <n> S, <n> HSP, "
* leave      - approved leave: "1 L, "
* holiday    - a holiday for the employee's states: "H"
* meeting    - an approved / completed meeting they created or organise: "MTG"
* N          - nothing reported.
Sundays / weekly-off days are ordinary days (owner decision 2026-12-18). Future dates stay blank.

WorkingDays = elapsed days - holidays - leave; NonReportingDays = count of N; Presence = ReportingDays + Meeting;
LastReportingDays = day of the month of the last reporting day.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.leaves.models import LeaveRequest
from app.modules.meetings.models import Meeting
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.erp_common import (
    LISTED_RULE,
    MONTH_FILTER,
    PEOPLE_FILTERS,
    VISIT_RULE,
    YEAR_FILTER,
    ListedIndex,
    counted_visits,
    days_between,
    report_people,
    selection_label,
    territories_of,
)
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import ist_dates
from app.modules.tourplan.calendar_rules import holidays_for_many

SUMMARY_COLUMNS = [
    ("working_days", "WorkingDays"),
    ("holidays", "Holidays"),
    ("reporting_days", "ReportingDays"),
    ("leave", "Leave"),
    ("last_reporting_day", "LastReportingDays"),
    ("non_reporting_days", "NonReportingDays"),
    ("presence", "Presence"),
    ("meeting", "Meeting"),
]


def _month_of(filters: dict[str, Any]) -> tuple[int, int]:
    from app.modules.reports.engine.catalog import period_from_filters

    _, _, first, _ = period_from_filters(filters)
    d = first or ist_today()
    return d.year, d.month


def _day_key(d: date) -> str:
    return f"d{d.day:02d}"


class MrWiseAttendanceReport(BaseReport):
    key = "mr_attendance"
    title = "MR Wise Attendance Report"
    group = "Field Activity"
    description = ("Month matrix per employee: working days, holidays, reporting days, leave, non-reporting days, "
                   "presence, meetings and each day's calls (D, NDV, C, NCV, S) or status (L, H, MTG, N).")
    landscape = True
    erp_layout = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    filter_fields = [MONTH_FILTER, YEAR_FILTER, *PEOPLE_FILTERS]
    footer = (
        "Codes: D = listed doctor, NDV = non-listed doctor, C = listed chemist, NCV = non-listed chemist, "
        "S = stockist, HSP = hospital, L = approved leave, H = holiday, MTG = approved meeting, N = nothing reported. "
        "Working days = days up to today minus holidays and leave (Sundays count as ordinary days). "
        f"{VISIT_RULE} {LISTED_RULE}"
    )

    def get_columns(self) -> list[ReportColumn]:
        return self.columns_for({})

    def columns_for(self, filters: dict[str, Any]) -> list[ReportColumn]:
        year, month = _month_of(filters)
        cols = [
            ReportColumn(key="user_name", label="UserName", type="string"),
            ReportColumn(key="territory_name", label="TerritoryName", type="string"),
            ReportColumn(key="territory_code", label="TerritoryCode", type="string", align="center"),
        ]
        cols += [ReportColumn(key=k, label=label, type="number", align="right") for k, label in SUMMARY_COLUMNS]
        for d in days_between(date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])):
            cols.append(ReportColumn(key=_day_key(d), label=d.strftime("%d_%m_%Y"), type="string", align="center"))
        return cols

    def sub_header(self, filters: dict[str, Any]) -> dict[str, str]:
        year, month = _month_of(filters)
        last = calendar.monthrange(year, month)[1]
        return {_day_key(date(year, month, n)): date(year, month, n).strftime("%A").upper() for n in range(1, last + 1)}

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        first, last = ist_dates(start_utc, end_utc)
        if not first or not last:
            year, month = _month_of(filters)
            first, last = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
        today = ist_today()
        elapsed = days_between(first, min(last, today))
        people = report_people(db, filters, user_ids)
        ids = [u.id for u in people]
        terr = territories_of(db, ids)

        visits = counted_visits(db, ids, first, last)
        listed = ListedIndex(db, visits)
        calls: dict[tuple[int, date], dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for v in visits:
            code = {"DOCTOR": ("D", "NDV"), "CHEMIST": ("C", "NCV")}.get(v.customer_type)
            if code:
                calls[(v.user_id, v.dcr_date)][code[0] if listed.listed(v) else code[1]] += 1
            elif v.customer_type == "STOCKIST":
                calls[(v.user_id, v.dcr_date)]["S"] += 1
            elif v.customer_type == "HOSPITAL":
                calls[(v.user_id, v.dcr_date)]["HSP"] += 1

        leave_days: dict[int, set[date]] = defaultdict(set)
        for lv in db.execute(select(LeaveRequest).where(
            LeaveRequest.user_id.in_(ids or [0]), LeaveRequest.status == "APPROVED",
            LeaveRequest.start_date <= last, LeaveRequest.end_date >= first,
        )).scalars():
            leave_days[lv.user_id] |= set(days_between(max(lv.start_date, first), min(lv.end_date, last)))

        meeting_days: dict[int, set[date]] = defaultdict(set)
        for m in db.execute(select(Meeting).where(
            or_(Meeting.created_by_id.in_(ids or [0]), Meeting.organiser_id.in_(ids or [0])),
            Meeting.status.in_(("APPROVED", "COMPLETED")), Meeting.is_deleted == False,  # noqa: E712
            Meeting.start_date < datetime.combine(last + timedelta(days=1), time.min),
            Meeting.end_date >= datetime.combine(first, time.min),
        )).scalars():
            span = set(days_between(max(m.start_date.date(), first), min(m.end_date.date(), last)))
            for uid in {m.created_by_id, m.organiser_id} & set(ids):
                meeting_days[uid] |= span

        months = sorted({(d.year, d.month) for d in days_between(first, last)})
        month_hols = [holidays_for_many(db, ids, y, mo) for y, mo in months]
        rows: list[dict[str, Any]] = []
        for u in people:
            hols: set[date] = set()
            for per_emp in month_hols:
                hols |= set(per_emp.get(u.id, {}))
            t_name, t_code = terr.get(u.id, ("", ""))
            row: dict[str, Any] = {"user_name": u.full_name, "territory_name": t_name, "territory_code": t_code}
            n_rep = n_leave = n_hol = n_meet = n_none = 0
            last_rep: int | None = None
            for d in elapsed:
                c = calls.get((u.id, d))
                if c:
                    n_rep += 1
                    last_rep = d.day
                    row[_day_key(d)] = "".join(f"{c[k]} {k}, " for k in ("D", "NDV", "C", "NCV", "S", "HSP") if c.get(k))
                elif d in leave_days.get(u.id, ()):
                    n_leave += 1
                    row[_day_key(d)] = "1 L, "
                elif d in hols:
                    n_hol += 1
                    row[_day_key(d)] = "H"
                elif d in meeting_days.get(u.id, ()):
                    n_meet += 1
                    row[_day_key(d)] = "MTG"
                else:
                    n_none += 1
                    row[_day_key(d)] = "N"
            row.update({
                "working_days": len(elapsed) - n_hol - n_leave,
                "holidays": n_hol,
                "reporting_days": n_rep,
                "leave": n_leave,
                "last_reporting_day": last_rep if last_rep is not None else 0,
                "non_reporting_days": n_none,
                "presence": n_rep + n_meet,
                "meeting": n_meet,
            })
            rows.append(row)
        return rows

    def total_row(self, items: list[dict[str, Any]], filters: dict[str, Any]) -> dict[str, Any] | None:
        if not items:
            return None
        out: dict[str, Any] = {"user_name": "TOTAL"}
        for k, _ in SUMMARY_COLUMNS:
            if k != "last_reporting_day":
                out[k] = sum(int(i.get(k) or 0) for i in items)
        return out

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "employees": len(items),
            "working_days": sum(int(i.get("working_days", 0)) for i in items),
            "reporting_days": sum(int(i.get("reporting_days", 0)) for i in items),
            "non_reporting_days": sum(int(i.get("non_reporting_days", 0)) for i in items),
            "leave_days": sum(int(i.get("leave", 0)) for i in items),
            "meeting_days": sum(int(i.get("meeting", 0)) for i in items),
            "holidays": sum(int(i.get("holidays", 0)) for i in items),
        }

    def parameters(self, filters: dict[str, Any], ctx: dict[str, Any]) -> list[tuple[str, Any]]:
        year, month = _month_of(filters)
        people = report_people(ctx["db"], filters, ctx.get("user_ids"))
        return [
            ("EMP. NAMES", selection_label(ctx["db"], filters, people)),
            ("MONTH", month),
            ("YEAR", year),
            ("FILTERS", str(filters.get("filter") or "ACTIVE").upper()),
            ("USER DETAIL", ctx["user_detail"]),
            ("DOWNLOADED ON", ctx["downloaded_on"]),
        ]


ReportEngineRegistry.register(MrWiseAttendanceReport)
