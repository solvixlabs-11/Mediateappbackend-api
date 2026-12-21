"""Task reminders, sent by the server through the normal in-app notifications (``notify_once``).

* Due soon: from 09:00 IST, an open task due tomorrow (or due today with a due time in the next 2 hours)
  reminds its assignee once per task per due date.
* Overdue: from 09:00 IST, an open task past its due date/time reminds its assignee once per day, and its
  creator (when someone else) once per task per due date.

Submitted, completed and cancelled tasks never get reminders. Each reminder has a fixed reference
(``task:{id}:DUE:{due}``, ``task:{id}:OVERDUE:{day}``), so repeated runs, restarts or several server processes
never send it twice. It runs from the same 15-minute scheduler as the attendance reminders.
Admins can switch it off with the setting ``tasks.reminders_enabled`` (default ON).
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.timezone import to_ist
from app.modules.notifications.events import notify_once
from app.modules.settings.service import SettingsService
from app.modules.tasks.models import OPEN_STATUSES, Task
from app.modules.tasks.repository import overdue_clause
from app.modules.users.models import User

NOTIFICATION_TYPE = "TASK"
SEND_FROM = time(9, 0)
SOON_WINDOW = timedelta(hours=2)


def reminders_enabled(db: Session) -> bool:
    value = SettingsService(db).get_setting_value("tasks.reminders_enabled", "ON")
    return str(value).strip().upper() not in ("OFF", "FALSE", "0", "NO")


def _due_text(task: Task) -> str:
    return f"{task.due_date:%d %b %Y}" + (f" {task.due_time:%I:%M %p}" if task.due_time else "")


def _active(db: Session, user_id: int | None) -> bool:
    if user_id is None:
        return False
    u = db.get(User, user_id)
    return bool(u and u.is_active and not u.is_deleted)


def run_task_reminders(db: Session, now: datetime | None = None) -> dict[str, int]:
    """Send due-soon and overdue reminders. ``now`` is UTC (naive), for tests."""
    sent = {"due_soon": 0, "overdue": 0}
    if not reminders_enabled(db):
        return sent
    local = to_ist(now or datetime.utcnow())
    today, now_t = local.date(), local.time().replace(microsecond=0)
    if now_t < SEND_FROM:
        return sent
    tomorrow = today + timedelta(days=1)
    soon_until = (datetime.combine(today, now_t) + SOON_WINDOW).time() if now_t < time(22, 0) else time(23, 59, 59)

    due_soon = (
        db.query(Task)
        .filter(
            Task.status.in_(OPEN_STATUSES),
            or_(
                Task.due_date == tomorrow,
                and_(Task.due_date == today, Task.due_time.isnot(None), Task.due_time >= now_t,
                     Task.due_time <= soon_until),
            ),
        )
        .all()
    )
    for task in due_soon:
        if not _active(db, task.assigned_to_id):
            continue
        sent["due_soon"] += notify_once(
            db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE,
            title=f"Task due soon: {task.title}", body=f"This task is due {_due_text(task)}.",
            reference_id=f"task:{task.id}:DUE:{task.due_date.isoformat()}",
        )

    overdue = db.query(Task).filter(overdue_clause(today, now_t)).all()
    for task in overdue:
        if _active(db, task.assigned_to_id):
            sent["overdue"] += notify_once(
                db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE,
                title=f"Task overdue: {task.title}", body=f"This task was due {_due_text(task)}. Please complete it.",
                reference_id=f"task:{task.id}:OVERDUE:{today.isoformat()}",
            )
        if task.created_by_id and task.created_by_id != task.assigned_to_id and _active(db, task.created_by_id):
            name = task.assigned_to.full_name if task.assigned_to else "The assignee"
            sent["overdue"] += notify_once(
                db, [task.created_by_id], notification_type=NOTIFICATION_TYPE,
                title=f"Task overdue: {task.title}", body=f"{name} has not finished a task due {_due_text(task)}.",
                reference_id=f"task:{task.id}:OVERDUE_CREATOR:{task.due_date.isoformat()}",
            )
    db.commit()
    return sent
