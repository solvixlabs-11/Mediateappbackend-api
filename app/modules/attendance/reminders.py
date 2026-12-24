"""Attendance reminders, sent by the server so they arrive even when the app is closed.

* From 10:00 IST (until 14:00): "You have not punched in yet" to MRs and Managers with no punch-in today,
  on working days only (no weekly off, no holiday for their states, no approved leave).
* From 22:00 IST (until midnight): "Your punch-out is still pending" to anyone punched in today but not out.

Each reminder is an in-app notification (plus an Expo push when push is switched on). It is sent at most once per
user per day: the notification carries a fixed reference (``att:remind:IN:2026-12-17``) that is unique per user in the
database, so repeated runs, a restart or several server processes never send it twice. The job runs
every 15 minutes, so a reminder still goes out if the server was down at 10:00 or 22:00.
Admins can switch reminders off with the setting ``attendance.reminders_enabled`` (default ON).
"""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.timezone import to_ist
from app.modules.attendance.models import Attendance
from app.modules.leaves.models import LeaveRequest
from app.modules.notifications.service import NotificationService
from app.modules.settings.service import SettingsService
from app.modules.tourplan.calendar_rules import holidays_for, weekly_off_dates
from app.modules.users.models import Role, User

logger = get_logger(__name__)

NOTIFICATION_TYPE = "ATTENDANCE"
FIELD_ROLES = ("MR", "MANAGER")
PUNCH_IN_FROM, PUNCH_IN_UNTIL = time(10, 0), time(14, 0)
PUNCH_OUT_FROM = time(22, 0)

PUNCH_IN_TITLE = "Punch-in reminder"
PUNCH_IN_TEXT = "You have not punched in yet. Please mark your attendance."
PUNCH_OUT_TITLE = "Punch-out reminder"
PUNCH_OUT_TEXT = "Your punch-out is still pending. Please complete your attendance."


def reminders_enabled(db: Session) -> bool:
    value = SettingsService(db).get_setting_value("attendance.reminders_enabled", "ON")
    return value.strip().upper() not in ("OFF", "FALSE", "0", "NO")


def _field_user_ids(db: Session) -> list[int]:
    rows = (
        db.query(User.id)
        .join(Role, Role.id == User.role_id)
        .filter(Role.code.in_(FIELD_ROLES), User.is_active == true(), User.is_deleted == False)  # noqa: E712
        .all()
    )
    return [r[0] for r in rows]


def is_working_day(db: Session, user_id: int, day: date) -> bool:
    if day in weekly_off_dates(db, day.year, day.month):
        return False
    if day in holidays_for(db, user_id, day.year, day.month):
        return False
    on_leave = (
        db.query(LeaveRequest.id)
        .filter(
            LeaveRequest.user_id == user_id,
            LeaveRequest.status == "APPROVED",
            LeaveRequest.start_date <= day,
            LeaveRequest.end_date >= day,
        )
        .first()
    )
    return on_leave is None


def _remind(db: Session, user_ids: list[int], title: str, body: str, reference_id: str) -> int:
    """Remind everyone who has not had this reminder yet; returns how many got it now."""
    told = NotificationService(db).notify(
        user_ids, notification_type=NOTIFICATION_TYPE, title=title, body=body, reference_id=reference_id
    )
    db.commit()
    return len(told)


def run_reminders(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Send the reminders that are due at ``now`` (naive UTC; default: the current time)."""
    sent = {"punch_in": 0, "punch_out": 0}
    if not reminders_enabled(db):
        return sent
    local = to_ist(now or datetime.utcnow())
    day, clock = local.date(), local.time()

    if PUNCH_IN_FROM <= clock < PUNCH_IN_UNTIL:
        punched = {
            r[0]
            for r in db.query(Attendance.user_id).filter(Attendance.date == day, Attendance.check_in_time.isnot(None))
        }
        due = [uid for uid in _field_user_ids(db) if uid not in punched and is_working_day(db, uid, day)]
        sent["punch_in"] = _remind(db, due, PUNCH_IN_TITLE, PUNCH_IN_TEXT, f"att:remind:IN:{day.isoformat()}")

    if clock >= PUNCH_OUT_FROM:
        field = set(_field_user_ids(db))
        open_today = [
            r[0]
            for r in db.query(Attendance.user_id).filter(
                Attendance.date == day, Attendance.check_in_time.isnot(None), Attendance.check_out_time.is_(None)
            )
            if r[0] in field
        ]
        sent["punch_out"] = _remind(
            db, open_today, PUNCH_OUT_TITLE, PUNCH_OUT_TEXT, f"att:remind:OUT:{day.isoformat()}"
        )

    return sent
