"""Runs the attendance and task reminders every 15 minutes inside the API process (APScheduler, already a dependency).

Started from the app's lifespan when ``settings.scheduler_enabled`` (on in staging/production, off in development
unless SCHEDULER_ENABLED=true). Several processes may run it at once: reminders are sent at most once per user
per day regardless (see reminders.py).
"""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.attendance.reminders import run_reminders
from app.modules.tasks.reminders import run_task_reminders

logger = get_logger(__name__)


def _tick() -> None:
    try:
        with SessionLocal() as db:
            sent = run_reminders(db)
            if sent["punch_in"] or sent["punch_out"]:
                logger.info("attendance reminders sent: %s", sent)
    except Exception as exc:  # a failed run must never stop the scheduler
        logger.warning("attendance reminder run failed: %s", exc)
    try:
        with SessionLocal() as db:
            sent = run_task_reminders(db)
            if sent["due_soon"] or sent["overdue"]:
                logger.info("task reminders sent: %s", sent)
    except Exception as exc:  # independent of the attendance run
        logger.warning("task reminder run failed: %s", exc)


def start_scheduler() -> BackgroundScheduler | None:
    if not get_settings().scheduler_enabled:
        return None
    scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(_tick, "cron", minute="*/15", id="attendance_reminders", max_instances=1, coalesce=True)
    scheduler.start()
    logger.info("scheduler started: attendance reminders every 15 minutes")
    return scheduler
