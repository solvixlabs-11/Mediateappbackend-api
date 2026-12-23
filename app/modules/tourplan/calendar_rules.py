"""Calendar rules of the Monthly Tour Plan: admin work days, holidays, pre-fill and the submission cutoff.

Settings (``app_settings``, seeded from ``seed/data/system_settings.json``; the defaults below apply when a row is
missing):

* ``tour_plan.weekly_off_days``          - ``SUN`` (default), ``SAT,SUN`` or ``NONE``: pre-filled as Admin work
  (there is no weekly-off day type in the Tour Plan; on these days the employee works at the office);
* ``tour_plan.alternate_saturday_offs``  - ``NONE`` (default), ``2,4`` or ``1,3`` (those Saturdays of the month);
* ``tour_plan.submission_cutoff_day``    - ``0`` = no cutoff (default); ``N`` = a month's plan must be submitted by
  day N of the previous month (IST). Admin may override it per plan, with a reason.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta

from sqlalchemy import or_, true
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.employee_areas.service import active_assigned_area_ids
from app.modules.holidays.models import Holiday
from app.modules.leaves.models import LeaveRequest
from app.modules.masters.models import Area, City
from app.modules.meetings.models import Meeting
from app.modules.settings.service import SettingsService
from app.modules.tourplan.schemas import PrefillDay
from app.modules.users.models import User

WEEKLY_OFF_KEY = "tour_plan.weekly_off_days"
ALT_SATURDAY_KEY = "tour_plan.alternate_saturday_offs"
CUTOFF_KEY = "tour_plan.submission_cutoff_day"
_DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}


def _setting(db: Session, key: str, default: str) -> str:
    return (SettingsService(db).get_setting_value(key, default) or default).strip().upper()


def month_days(year: int, month: int) -> list[date]:
    return [date(year, month, d) for d in range(1, calendar.monthrange(year, month)[1] + 1)]


def weekly_off_dates(db: Session, year: int, month: int) -> set[date]:
    raw = _setting(db, WEEKLY_OFF_KEY, "SUN")
    weekdays = {_DAYS[p.strip()] for p in raw.split(",") if p.strip() in _DAYS}
    alt = {int(p) for p in _setting(db, ALT_SATURDAY_KEY, "NONE").split(",") if p.strip().isdigit()}
    out: set[date] = set()
    saturday_no = 0
    for d in month_days(year, month):
        if d.weekday() == 5:
            saturday_no += 1
            if saturday_no in alt:
                out.add(d)
        if d.weekday() in weekdays:
            out.add(d)
    return out


def employee_state_ids(db: Session, employee_id: int) -> set[int]:
    """States of the employee's currently assigned working areas."""
    area_ids = active_assigned_area_ids(db, employee_id)
    if not area_ids:
        return set()
    rows = db.query(City.state_id).join(Area, Area.city_id == City.id).filter(Area.id.in_(area_ids)).distinct()
    return {r[0] for r in rows}


def holidays_for(db: Session, employee_id: int, year: int, month: int) -> dict[date, str]:
    """Active holidays of the month that apply to the employee: national ones plus those of their states."""
    first, last = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    states = employee_state_ids(db, employee_id)
    q = db.query(Holiday).filter(
        Holiday.holiday_date >= first, Holiday.holiday_date <= last,
        Holiday.is_active == True, Holiday.is_deleted == False,  # noqa: E712
        or_(Holiday.state_id.is_(None), Holiday.state_id.in_(states or {0})),
    ).order_by(Holiday.holiday_date, Holiday.name)
    out: dict[date, str] = {}
    for h in q:
        out[h.holiday_date] = f"{out[h.holiday_date]}, {h.name}" if h.holiday_date in out else h.name
    return out


def employee_state_ids_many(db: Session, employee_ids: list[int]) -> dict[int, set[int]]:
    """``employee_state_ids`` for many employees in one query per 1,000 ids (same area rules)."""
    out: dict[int, set[int]] = {}
    ids = list(dict.fromkeys(employee_ids))
    for i in range(0, len(ids), 1000):
        rows = (
            db.query(EmployeeAreaAssignment.employee_id, City.state_id)
            .join(Area, Area.id == EmployeeAreaAssignment.area_id)
            .join(User, User.id == EmployeeAreaAssignment.employee_id)
            .join(City, City.id == Area.city_id)
            .filter(
                EmployeeAreaAssignment.employee_id.in_(ids[i : i + 1000]),
                EmployeeAreaAssignment.is_active == true(),
                EmployeeAreaAssignment.is_deleted == False,  # noqa: E712
                Area.is_active == true(),
                Area.is_deleted == False,  # noqa: E712
                User.is_active == true(),
                User.is_deleted == False,  # noqa: E712
            )
            .distinct()
        )
        for emp_id, state_id in rows:
            out.setdefault(emp_id, set()).add(state_id)
    return out


def holidays_for_many(db: Session, employee_ids: list[int], year: int, month: int) -> dict[int, dict[date, str]]:
    """``holidays_for`` for many employees with two queries instead of ~3 per employee (same result)."""
    if not employee_ids:
        return {}
    first, last = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    states = employee_state_ids_many(db, employee_ids)
    all_states = set().union(*states.values()) if states else set()
    month_holidays = db.query(Holiday).filter(
        Holiday.holiday_date >= first, Holiday.holiday_date <= last,
        Holiday.is_active == True, Holiday.is_deleted == False,  # noqa: E712
        or_(Holiday.state_id.is_(None), Holiday.state_id.in_(all_states or {0})),
    ).order_by(Holiday.holiday_date, Holiday.name).all()
    result: dict[int, dict[date, str]] = {}
    for emp_id in employee_ids:
        mine = states.get(emp_id, set())
        out: dict[date, str] = {}
        for h in month_holidays:  # database order (holiday_date, name), as in ``holidays_for``
            if h.state_id is None or h.state_id in mine:
                out[h.holiday_date] = f"{out[h.holiday_date]}, {h.name}" if h.holiday_date in out else h.name
        result[emp_id] = out
    return result


def prefill_days(db: Session, employee_id: int, year: int, month: int) -> list[PrefillDay]:
    """Holiday > admin work (weekly-off setting) > approved leave > approved meeting, one suggestion per date."""
    first, last = date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    found: dict[date, PrefillDay] = {}

    def put(day: date, day_type: str, source: str, label: str) -> None:
        if first <= day <= last and day not in found:
            found[day] = PrefillDay(work_date=day, day_type=day_type, source=source, label=label)

    for day, name in holidays_for(db, employee_id, year, month).items():
        put(day, "HOLIDAY", "HOLIDAY", name)
    for day in sorted(weekly_off_dates(db, year, month)):
        put(day, "ADMIN_WORK", "ADMIN_WORK", f"Admin work ({day:%A})")
    leaves = db.query(LeaveRequest).filter(
        LeaveRequest.user_id == employee_id, LeaveRequest.status == "APPROVED",
        LeaveRequest.start_date <= last, LeaveRequest.end_date >= first,
    )
    for leave in leaves:
        day = max(leave.start_date, first)
        while day <= min(leave.end_date, last):
            put(day, "LEAVE", "LEAVE", f"Approved leave ({leave.leave_type.replace('_', ' ').title()})")
            day += timedelta(days=1)
    meetings = db.query(Meeting).filter(
        or_(Meeting.created_by_id == employee_id, Meeting.organiser_id == employee_id),
        Meeting.status.in_(("APPROVED", "COMPLETED")), Meeting.is_deleted == False,  # noqa: E712
        Meeting.start_date < datetime.combine(last + timedelta(days=1), time.min),
        Meeting.end_date >= datetime.combine(first, time.min),
    )
    for m in meetings:
        day = max(m.start_date.date(), first)
        while day <= min(m.end_date.date(), last):
            put(day, "MEETING", "MEETING", f"Meeting: {m.agenda}")
            day += timedelta(days=1)
    return [found[d] for d in sorted(found)]


def cutoff_day(db: Session) -> int:
    raw = _setting(db, CUTOFF_KEY, "0")
    return int(raw) if raw.isdigit() else 0


def submission_deadline(db: Session, year: int, month: int) -> date | None:
    """Last day a plan for (year, month) may be submitted by its owner, or None when there is no cutoff."""
    day = cutoff_day(db)
    if day <= 0:
        return None
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    return date(py, pm, min(day, calendar.monthrange(py, pm)[1]))


def cutoff_passed(db: Session, year: int, month: int) -> bool:
    deadline = submission_deadline(db, year, month)
    return deadline is not None and ist_today() > deadline
