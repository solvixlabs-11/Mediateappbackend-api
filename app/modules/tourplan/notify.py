"""Tour Plan notifications, through the existing in-app ``notifications`` table (no second provider).

Duplicate protection: every event has a deterministic ``reference_id`` (for example ``tp:12:SUBMITTED:2``) and a
recipient is skipped when a notification with the same ``(user_id, type, reference_id)`` already exists, so a
retried request never notifies twice. Push delivery (Expo) is best effort and runs only after the transaction
has committed; see ``app.modules.notifications.push``.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.visibility import ADMIN_CODES
from app.modules.notifications.models import Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.users.models import Role, User

NOTIFICATION_TYPE = "TOURPLAN"


def active_admin_ids(db: Session) -> list[int]:
    return [
        row[0]
        for row in db.query(User.id)
        .join(Role, Role.id == User.role_id)
        .filter(Role.code.in_(ADMIN_CODES), User.is_active == true(), User.is_deleted == False)  # noqa: E712
        .all()
    ]


class TourPlanNotifier:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)
        self._pushes: list[tuple[list[int], str, str, str]] = []

    def send(self, user_ids: Iterable[int | None], *, title: str, body: str, reference_id: str) -> int:
        """Create the in-app notification for each distinct recipient that has not got this event yet."""
        created = 0
        recipients = []
        for uid in dict.fromkeys(u for u in user_ids if u is not None):
            exists = (
                self.db.query(Notification.id)
                .filter(
                    Notification.user_id == uid,
                    Notification.notification_type == NOTIFICATION_TYPE,
                    Notification.reference_id == reference_id,
                )
                .first()
            )
            if exists:
                continue
            self.repo.create(
                user_id=uid, title=title[:150], body=body, notification_type=NOTIFICATION_TYPE, reference_id=reference_id
            )
            recipients.append(uid)
            created += 1
        if recipients:
            self._pushes.append((recipients, title, body, reference_id))
        return created

    def flush_push(self) -> None:
        """Call after ``commit()``. Never raises: a push failure must not undo a saved Tour Plan action."""
        pushes, self._pushes = self._pushes, []
        if not pushes:
            return
        try:
            from app.modules.notifications.push import send_push

            for user_ids, title, body, reference_id in pushes:
                send_push(self.db, user_ids, title, body, {"type": NOTIFICATION_TYPE, "reference_id": reference_id})
        except Exception:  # pragma: no cover - best effort by design
            pass
