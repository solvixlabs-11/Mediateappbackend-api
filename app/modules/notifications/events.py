"""Small helpers other modules use to raise in-app notifications (Leave today; Tour Plan has its own notifier).

Same duplicate protection as the Tour Plan notifier: every event carries a deterministic ``reference_id`` and a
recipient who already has that ``(type, reference_id)`` is skipped, so a retried request never notifies twice.
In-app only; push stays off until it has been verified on a real device (see ``push.py``).
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.users.models import ManagerMRAssignment


def approver_ids_for(db: Session, requester_id: int) -> list[int]:
    """Who is asked to decide a request: the requester's active Manager(s) and the Admins (who can decide anything)."""
    from app.modules.tourplan.notify import active_admin_ids  # lazy: tourplan imports notifications

    managers = [
        row[0]
        for row in db.query(ManagerMRAssignment.manager_id)
        .filter(
            ManagerMRAssignment.mr_id == requester_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .all()
    ]
    recipients = [m for m in dict.fromkeys(managers) if m != requester_id]
    admins = [a for a in active_admin_ids(db) if a != requester_id]
    return list(dict.fromkeys(recipients + admins))


def notify_once(
    db: Session,
    user_ids: Iterable[int | None],
    *,
    notification_type: str,
    title: str,
    body: str,
    reference_id: str,
) -> int:
    """Add the notification for each distinct recipient who has not got this event yet. Does not commit."""
    repo = NotificationRepository(db)
    created = 0
    for uid in dict.fromkeys(u for u in user_ids if u is not None):
        exists = (
            db.query(Notification.id)
            .filter(
                Notification.user_id == uid,
                Notification.notification_type == notification_type,
                Notification.reference_id == reference_id,
            )
            .first()
        )
        if exists:
            continue
        repo.create(
            user_id=uid, title=title[:150], body=body, notification_type=notification_type, reference_id=reference_id
        )
        created += 1
    return created
