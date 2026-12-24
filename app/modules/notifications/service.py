"""The one place that creates notifications, plus the operations of a user's own inbox.

``NotificationService.notify`` is the only way for the rest of the application to raise a notification
(``events.py`` has the ready-made events). It guarantees that

* the same event never notifies the same person twice, also when two requests run at the same moment;
* the person who did it, and inactive or deleted accounts, are left out;
* a failure here never undoes or blocks the business operation it belongs to (see ``isolated``).

Rows are added to the caller's transaction and never committed here: if the operation is rolled back, so are they.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import text as sql
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.modules.notifications.catalog import should_push, target_for
from app.modules.notifications.delivery import enqueue
from app.modules.notifications.models import Notification
from app.modules.notifications.realtime import CREATED, READ, REMOVED, Change, changed
from app.modules.notifications.recipients import active_only
from app.modules.notifications.repository import NotificationRepository, insert_each
from app.modules.notifications.schemas import (
    DeviceTokenRegisterRequest,
    DeviceTokenResponse,
    NotificationCreate,
    NotificationResponse,
    NotificationSummaryResponse,
    NotificationTarget,
)
from app.modules.notifications.text import clean_text, fit_title
from app.modules.users.models import User

logger = get_logger(__name__)

Recipients = Iterable[int | None] | Callable[[], Iterable[int | None]]
_IN_CHUNK = 1000  # SQL Server allows at most 2,100 parameters per statement
# Look-ups made while creating notifications skip rows another request has not committed yet, instead of waiting for
# them: two requests that each notify several people could otherwise wait for each other (a deadlock). Skipping is
# safe because the unique index has the final word.
SKIP_LOCKED = "WITH (READPAST)"


def _transaction_id(db: Session) -> int | None:
    """The database's own number for the open, usable transaction; ``None`` when there is none (or it is doomed)."""
    if db.get_bind().dialect.name != "mssql":
        return 0
    state, number = db.execute(sql("SELECT XACT_STATE(), CURRENT_TRANSACTION_ID()")).one()
    return number if state == 1 else None


def _same_transaction(db: Session, number: int | None) -> bool:
    """False when the database has thrown the caller's transaction away (for example as a deadlock victim).

    Going on would report success for a business change that was silently lost. Asking only "is a transaction open?"
    is not enough: the driver opens a new, empty one by itself, so its number is compared.
    """
    try:
        return number is not None and _transaction_id(db) == number
    except Exception:
        return False


@contextmanager
def isolated(db: Session, what: str) -> Iterator[None]:
    """Run notification work so that its failure cannot fail, undo or falsify the caller's operation.

    * The caller's own pending changes are flushed first, outside the protection: their errors are never hidden.
    * The work runs in a savepoint. If it fails, only the savepoint is undone and the error is logged.
    * If the database gave up the whole transaction, the error is raised: the operation really did fail.
    """
    db.flush()
    number: int | None = None
    try:
        with db.begin_nested():
            number = _transaction_id(db)
            yield
            db.flush()
    except Exception as exc:
        if not _same_transaction(db, number):
            raise
        # The driver's message only: the SQL parameters would put names and reasons into the log.
        detail = str(exc.orig)[:200] if isinstance(exc, DBAPIError) else str(exc)[:200]
        logger.error("notification %s was not created: %s: %s", what, type(exc).__name__, detail)


class NotificationService:
    """Creates notifications and serves a user's inbox."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)

    # ------------------------------------------------------------------ creating
    def notify(
        self,
        recipients: Recipients,
        *,
        notification_type: str,
        title: str,
        body: str,
        reference_id: str,
        actor_id: int | None = None,
    ) -> list[int]:
        """Tell each distinct active recipient about one event. Returns the user ids that got it now.

        ``reference_id`` identifies the event (formats: ``catalog.py``). ``recipients`` may be a function, so that a
        failure while working them out is covered as well. Never raises for a notification problem.
        """
        notified: list[int] = []
        with isolated(self.db, reference_id):
            ids = recipients() if callable(recipients) else recipients
            wanted = [u for u in active_only(self.db, ids) if u != actor_id]
            told = self._already_told(wanted, notification_type, reference_id)
            notified = self.add_rows(
                [u for u in wanted if u not in told],
                notification_type=notification_type,
                title=title,
                body=body,
                reference_id=reference_id,
                dedupe=True,
            )
        return notified

    def _already_told(self, user_ids: list[int], notification_type: str, reference_id: str) -> set[int]:
        """Who already has this event. Compares ``reference_id``, so rows from before ``dedupe_key`` count too."""
        found: set[int] = set()
        for i in range(0, len(user_ids), _IN_CHUNK):
            found |= {
                r[0]
                for r in self.db.query(Notification.user_id)
                .with_hint(Notification, SKIP_LOCKED, "mssql")
                .filter(
                    Notification.user_id.in_(user_ids[i : i + _IN_CHUNK]),
                    Notification.notification_type == notification_type,
                    Notification.reference_id == reference_id,
                )
            }
        return found

    def add_rows(
        self,
        user_ids: list[int],
        *,
        notification_type: str,
        title: str,
        body: str,
        reference_id: str | None,
        dedupe: bool = False,
        broadcast_id: int | None = None,
        is_important: bool = False,
    ) -> list[int]:
        """Insert one row per user and return the users it was added for. Raises on errors; most callers want ``notify``.

        With ``dedupe`` the unique index decides: a user another request notified in the meantime is skipped.
        What the policy allows to be pushed is also put in the push outbox; if that fails, the notifications stay.
        """
        now = datetime.utcnow()
        shared = {
            "title": fit_title(title),
            "body": clean_text(body),
            "notification_type": notification_type,
            "reference_id": reference_id,
            "dedupe_key": f"{notification_type}|{reference_id}" if dedupe else None,
            "broadcast_id": broadcast_id,
            "is_read": False,
            "created_at": now,
        }
        if not user_ids:
            return []
        added = self._insert_new(user_ids, shared) if dedupe else self._insert(user_ids, shared)
        if added and should_push(reference_id, is_important=is_important):
            with isolated(self.db, f"push for {reference_id}"):
                enqueue(self.db, added, dedupe_key=shared["dedupe_key"], broadcast_id=broadcast_id)
        if added:
            changed(self.db, Change(CREATED, frozenset(added), dedupe_key=shared["dedupe_key"], broadcast_id=broadcast_id))
        return added

    def _insert_new(self, user_ids: list[int], shared: dict[str, Any]) -> list[int]:
        """Insert for everyone who does not have this event yet, and return them."""
        try:
            with self.db.begin_nested():
                return self._insert(user_ids, shared)
        except IntegrityError:
            pass  # someone was notified by another request since we looked: add the others one by one
        added = []
        for uid in user_ids:
            try:
                with self.db.begin_nested():
                    self._insert([uid], shared)
                added.append(uid)
            except IntegrityError:
                if not self._already_told([uid], shared["notification_type"], shared["reference_id"] or ""):
                    raise  # not a duplicate: a real error
        return added

    def _insert(self, user_ids: list[int], shared: dict[str, Any]) -> list[int]:
        insert_each(self.db, Notification.__table__, [{"user_id": u, **shared} for u in user_ids])
        return list(user_ids)

    def create_notification(self, payload: NotificationCreate) -> NotificationResponse:
        """A free-form message from an Admin to one person (no duplicate check: it is not an event)."""
        if not active_only(self.db, [payload.user_id]):
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"No active user with id {payload.user_id}.")
        notif = Notification(
            user_id=payload.user_id,
            title=payload.title,
            body=payload.body,
            notification_type=payload.notification_type.upper(),
            reference_id=payload.reference_id,
            is_read=False,
            created_at=datetime.utcnow(),
        )
        self.db.add(notif)
        self.db.flush()
        changed(self.db, Change(CREATED, frozenset([notif.user_id]), notification_id=notif.id))
        self.db.commit()
        return self._to_response(notif)

    # ------------------------------------------------------------------ inbox
    def _to_response(self, notif: Notification) -> NotificationResponse:
        found = target_for(notif.reference_id)
        return NotificationResponse(
            id=notif.id,
            user_id=notif.user_id,
            title=notif.title,
            body=notif.body,
            notification_type=notif.notification_type,
            reference_id=notif.reference_id,
            is_read=notif.is_read,
            read_at=notif.read_at,
            created_at=notif.created_at,
            target=NotificationTarget(screen=found[0], entity_type=found[1], entity_id=found[2]) if found else None,
        )

    def _with_actions(self, user: User, items: list[Notification]) -> list[NotificationResponse]:
        """Responses carrying the approval each notification is about (and whether ``user`` may act on it)."""
        # imported here: actions.py imports the approvals / tour plan services, which import notifications
        from app.modules.notifications.actions import resolve_actions

        actions = resolve_actions(self.db, user, items)
        out = [self._to_response(n) for n in items]
        for resp in out:
            resp.action = actions.get(resp.id)
        return out

    def _own(self, user_id: int, notification_id: int) -> Notification:
        notif = self.repo.get_by_id(notification_id, user_id)
        if not notif:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Notification {notification_id} not found.",
            )
        return notif

    def list_notifications(
        self,
        user: User,
        unread_only: bool = False,
        notification_type: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[NotificationResponse]:
        """Fetch notifications for current user."""
        items = self.repo.list_by_user(
            user_id=user.id,
            unread_only=unread_only,
            notification_type=notification_type,
            skip=skip,
            limit=limit,
        )
        return self._with_actions(user, items)

    def get_notification(self, user: User, notification_id: int) -> NotificationResponse:
        """One of the user's own notifications."""
        return self._with_actions(user, [self._own(user.id, notification_id)])[0]

    def get_summary(self, user_id: int) -> NotificationSummaryResponse:
        """Count unread and total for badges."""
        return NotificationSummaryResponse(**self.repo.count_summary(user_id))

    def mark_as_read(self, user_id: int, notification_id: int) -> NotificationResponse:
        """Mark single notification as read."""
        notif = self._own(user_id, notification_id)
        if not notif.is_read:
            self.repo.mark_as_read(notif)
            changed(self.db, Change(READ, frozenset([user_id]), notification_id=notif.id))
        self.db.commit()
        return self._to_response(notif)

    def mark_all_as_read(self, user_id: int) -> dict[str, int]:
        """Mark all unread notifications as read."""
        affected = self.repo.mark_all_as_read(user_id)
        if affected:
            changed(self.db, Change(READ, frozenset([user_id])))
        self.db.commit()
        return {"marked_read_count": affected}

    def delete_notification(self, user_id: int, notification_id: int) -> None:
        """Remove it from the user's list (the record itself is kept)."""
        self.repo.hide(self._own(user_id, notification_id))
        changed(self.db, Change(REMOVED, frozenset([user_id]), notification_id=notification_id))
        self.db.commit()

    # ------------------------------------------------------------------ push tokens
    def register_device_token(self, user: User, payload: DeviceTokenRegisterRequest) -> DeviceTokenResponse:
        """Register a push token for the caller's login session (session and phone come from the access token)."""
        token = self.repo.upsert_device_token(
            user_id=user.id,
            token=payload.token,
            platform=payload.platform,
            session_id=getattr(user, "session_id", None),
            device_id=getattr(user, "session_device_id", None),
        )
        self.db.commit()
        return DeviceTokenResponse.model_validate(token)

    def unregister_device_token(self, user_id: int, token: str) -> dict[str, int]:
        """Stop pushes to this phone (called by the app at logout)."""
        count = self.repo.deactivate_device_token(user_id, token, "LOGOUT")
        self.db.commit()
        return {"deactivated_count": count}
