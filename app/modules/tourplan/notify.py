"""Tour Plan notifications, through the central ``NotificationService`` (no second path).

Every event has a deterministic ``reference_id`` (for example ``tp:12:SUBMITTED:2``), so a retried request never
notifies twice. Pushing is not done here: the service puts what may be pushed in the outbox (``notifications.delivery``).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.modules.notifications.catalog import TOURPLAN as NOTIFICATION_TYPE
from app.modules.notifications.recipients import admin_ids as active_admin_ids
from app.modules.notifications.service import NotificationService, Recipients

__all__ = ["NOTIFICATION_TYPE", "TourPlanNotifier", "active_admin_ids"]


class TourPlanNotifier:
    def __init__(self, db: Session) -> None:
        self.db = db

    def send(self, user_ids: Recipients, *, title: str, body: str, reference_id: str) -> int:
        """Create the in-app notification for each distinct active recipient that has not got this event yet."""
        told = NotificationService(self.db).notify(
            user_ids, notification_type=NOTIFICATION_TYPE, title=title, body=body, reference_id=reference_id
        )
        return len(told)
