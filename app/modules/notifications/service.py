"""Service layer for in-app notifications and push notifications."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.modules.notifications.models import Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.notifications.schemas import (
    DeviceTokenRegisterRequest,
    DeviceTokenResponse,
    NotificationCreate,
    NotificationResponse,
    NotificationSummaryResponse,
)
from app.modules.users.models import User


class NotificationService:
    """Business operations on notifications."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = NotificationRepository(db)

    def _to_response(self, notif: Notification) -> NotificationResponse:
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

    def get_summary(self, user_id: int) -> NotificationSummaryResponse:
        """Count unread and total for badges."""
        data = self.repo.count_summary(user_id)
        return NotificationSummaryResponse(**data)

    def mark_as_read(self, user_id: int, notification_id: int) -> NotificationResponse:
        """Mark single notification as read."""
        notif = self.repo.get_by_id(notification_id, user_id)
        if not notif:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Notification {notification_id} not found.",
            )
        self.repo.mark_as_read(notif)
        self.db.commit()
        return self._to_response(notif)

    def mark_all_as_read(self, user_id: int) -> dict[str, int]:
        """Mark all unread notifications as read."""
        affected = self.repo.mark_all_as_read(user_id)
        self.db.commit()
        return {"marked_read_count": affected}

    def delete_notification(self, user_id: int, notification_id: int) -> None:
        """Delete notification."""
        notif = self.repo.get_by_id(notification_id, user_id)
        if not notif:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Notification {notification_id} not found.",
            )
        self.repo.delete(notif)
        self.db.commit()

    def create_notification(self, payload: NotificationCreate) -> NotificationResponse:
        """Create a new notification."""
        notif = self.repo.create(
            user_id=payload.user_id,
            title=payload.title,
            body=payload.body,
            notification_type=payload.notification_type,
            reference_id=payload.reference_id,
        )
        self.db.commit()
        return self._to_response(notif)

    def register_device_token(
        self, user_id: int, payload: DeviceTokenRegisterRequest
    ) -> DeviceTokenResponse:
        """Register push device token."""
        token = self.repo.upsert_device_token(
            user_id=user_id,
            token=payload.token,
            platform=payload.platform,
        )
        self.db.commit()
        return DeviceTokenResponse(
            id=token.id,
            user_id=token.user_id,
            token=token.token,
            platform=token.platform,
            is_active=token.is_active,
            created_at=token.created_at,
        )

    def broadcast_notification(
        self,
        title: str,
        body: str,
        notification_type: str = "ANNOUNCEMENT",
        role: str = "ALL",
        sender_id: int | None = None,
    ) -> dict[str, Any]:
        """Broadcast an alert notification to all active field representatives or a specific role."""
        from app.modules.users.models import Role, User
        q = self.db.query(User).filter(User.is_active == True)  # noqa: E712
        if role and role != "ALL":
            q = q.join(User.role).filter(Role.code == role.upper())
        users = q.all()

        created_count = 0
        for u in users:
            self.repo.create(
                user_id=u.id,
                title=title,
                body=body,
                notification_type=notification_type,
                reference_id=f"broadcast-{sender_id or 0}",
            )
            created_count += 1

        self.db.commit()
        return {
            "sent_count": created_count,
            "target_role": role,
            "title": title,
            "message": f"Successfully broadcast notification to {created_count} employees.",
        }
