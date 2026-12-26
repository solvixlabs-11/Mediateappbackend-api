"""Runs the push delivery worker every 30 seconds inside the API process.

It has its own switch, ``PUSH_WORKER_ENABLED`` (default false in every environment). It never starts the attendance and
task reminders (``SCHEDULER_ENABLED``), and those never start it. Even when it runs, nothing is sent while the system
setting ``notifications.push_enabled`` is OFF.
"""

from __future__ import annotations

from collections.abc import Callable

from apscheduler.schedulers.background import BackgroundScheduler

from app.core.config import get_settings
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.notifications.delivery import DeliveryWorker
from app.modules.notifications.push import mask

logger = get_logger(__name__)

INTERVAL_SECONDS = 30


def tick(worker: DeliveryWorker) -> None:
    """One round; a failed one is logged and the next still runs."""
    try:
        done = {k: n for k, n in worker.run_once().items() if n}
        if done:
            logger.info("push delivery: %s", done)
    except Exception as exc:
        # the driver's message only: SQL parameters could contain push tokens
        logger.error("push delivery run failed: %s: %s", type(exc).__name__, mask(str(getattr(exc, "orig", "")))[:200])


def start_push_worker() -> Callable[[], None] | None:
    """Start it if it is switched on. Returns the function that stops it."""
    if not get_settings().PUSH_WORKER_ENABLED:
        return None
    worker = DeliveryWorker(SessionLocal)
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        tick, "interval", args=[worker], seconds=INTERVAL_SECONDS, id="push_delivery", max_instances=1, coalesce=True
    )
    scheduler.start()
    logger.info("push delivery worker started: every %s seconds", INTERVAL_SECONDS)

    def stop() -> None:
        worker.stopping.set()  # a round in progress finishes its current request and ends
        scheduler.shutdown(wait=False)

    return stop
