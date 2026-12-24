"""Repository for notifications and push device tokens."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, insert
from sqlalchemy.orm import Session

from app.modules.notifications.models import DeviceToken, Notification

HISTORY_DAYS = 365


def history_start() -> datetime:
    """Older notifications are no longer listed. They are not deleted: no purge has been approved."""
    return datetime.utcnow() - timedelta(days=HISTORY_DAYS)


def insert_each(db: Session, table: Any, rows: list[dict[str, Any]]) -> None:
    """One plain INSERT per row, asking for no ids back.

    Both parts matter on SQL Server when several requests run at once. Given a list, SQLAlchemy sends one statement for
    many rows; SQL Server may then check the foreign key by scanning the other table, which waits for unrelated rows
    of unfinished requests and deadlocks with them. And if ids are asked for (``OUTPUT``), a statement that fails
    half-way leaves the connection busy and the savepoint unusable.
    """
    statement = insert(table).inline()
    for row in rows:
        db.execute(statement, row)


class NotificationRepository:
    """Handles database transactions for notifications."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _visible(self):
        """What people can see: not removed by them, from the last 365 days."""
        return self.db.query(Notification).filter(
            Notification.hidden_at.is_(None), Notification.created_at >= history_start()
        )

    def _inbox(self, user_id: int):
        return self._visible().filter(Notification.user_id == user_id)

    def unread_counts(self, user_ids: set[int]) -> dict[int, int]:
        """The unread badge of several people at once."""
        counts, ids = dict.fromkeys(user_ids, 0), sorted(user_ids)
        for i in range(0, len(ids), 1000):  # SQL Server allows at most 2,100 parameters
            unread = self._visible().filter(
                Notification.user_id.in_(ids[i : i + 1000]), Notification.is_read == False  # noqa: E712
            )
            columns = (Notification.user_id, func.count(Notification.id))
            counts.update(row.tuple() for row in unread.with_entities(*columns).group_by(Notification.user_id))
        return counts

    def list_by_user(
        self,
        user_id: int,
        unread_only: bool = False,
        notification_type: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[Notification]:
        """Fetch notifications for a specific user ordered latest first."""
        query = self._inbox(user_id)
        if unread_only:
            query = query.filter(Notification.is_read == False)  # noqa: E712
        if notification_type:
            query = query.filter(Notification.notification_type == notification_type.upper())

        # id breaks ties, so rows created in the same instant never repeat or go missing between pages
        return query.order_by(Notification.created_at.desc(), Notification.id.desc()).offset(skip).limit(limit).all()

    def count_summary(self, user_id: int) -> dict[str, int]:
        """Count unread and total notifications."""
        unread = func.sum(case((Notification.is_read == False, 1), else_=0))  # noqa: E712
        total, unread_count = self._inbox(user_id).with_entities(func.count(Notification.id), unread).one()
        return {"unread_count": int(unread_count or 0), "total_count": total}

    def get_by_id(self, notification_id: int, user_id: int) -> Notification | None:
        """Fetch notification belonging to user."""
        return self._inbox(user_id).filter(Notification.id == notification_id).first()

    def mark_as_read(self, notification: Notification) -> Notification:
        """Mark single notification read."""
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = datetime.utcnow()
            self.db.flush()
        return notification

    def mark_all_as_read(self, user_id: int) -> int:
        """Mark all unread notifications as read for a user."""
        affected = (
            self._inbox(user_id)
            .filter(Notification.is_read == False)  # noqa: E712
            .update({"is_read": True, "read_at": datetime.utcnow()}, synchronize_session="fetch")
        )
        self.db.flush()
        return affected

    def hide(self, notification: Notification) -> None:
        """Remove it from the user's list. The row stays, so the same event can never notify them again."""
        notification.hidden_at = datetime.utcnow()
        self.db.flush()

    def upsert_device_token(
        self,
        user_id: int,
        token: str,
        platform: str = "ANDROID",
        *,
        session_id: str | None = None,
        device_id: str | None = None,
    ) -> DeviceToken:
        """Register or update a push token, tied to the login session that registered it."""
        now = datetime.utcnow()
        record = self.db.query(DeviceToken).filter(DeviceToken.token == token).first()
        if record is None:
            record = DeviceToken(token=token, created_at=now)
            self.db.add(record)
        record.user_id = user_id
        record.platform = platform.upper()
        record.is_active = True
        record.session_id = session_id
        record.device_id = device_id
        record.deactivated_at = record.deactivated_reason = None
        record.updated_at = now
        if device_id:
            # one phone has one current token, whoever used it before
            self.db.query(DeviceToken).filter(
                DeviceToken.device_id == device_id, DeviceToken.token != token, DeviceToken.is_active == True  # noqa: E712
            ).update(
                {"is_active": False, "deactivated_at": now, "deactivated_reason": "REPLACED", "updated_at": now},
                synchronize_session="fetch",
            )
        self.db.flush()
        return record

    def deactivate_device_token(self, user_id: int, token: str, reason: str) -> int:
        """Switch off the user's own token. Returns how many were active."""
        now = datetime.utcnow()
        count = (
            self.db.query(DeviceToken)
            .filter(DeviceToken.user_id == user_id, DeviceToken.token == token, DeviceToken.is_active == True)  # noqa: E712
            .update(
                {"is_active": False, "deactivated_at": now, "deactivated_reason": reason, "updated_at": now},
                synchronize_session="fetch",
            )
        )
        self.db.flush()
        return count
