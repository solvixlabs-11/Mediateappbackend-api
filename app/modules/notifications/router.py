"""Notifications REST API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.notifications.broadcasts import BroadcastService
from app.modules.notifications.schemas import (
    BroadcastAudience,
    BroadcastCreate,
    BroadcastOptionsResponse,
    BroadcastPage,
    BroadcastPreviewResponse,
    BroadcastResponse,
    DeviceTokenRegisterRequest,
    DeviceTokenResponse,
    DeviceTokenUnregisterRequest,
    NotificationBroadcastRequest,
    NotificationCreate,
    NotificationResponse,
    NotificationSummaryResponse,
)
from app.modules.notifications.service import NotificationService
from app.modules.users.models import User

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get(
    "/summary",
    response_model=NotificationSummaryResponse,
    summary="Get unread badge counters",
)
def get_notification_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationSummaryResponse:
    """Return count of unread and total notifications."""
    service = NotificationService(db)
    return service.get_summary(current_user.id)


@router.get(
    "",
    response_model=list[NotificationResponse],
    summary="List notifications for current user",
)
def list_notifications(
    unread_only: bool = Query(False, description="Filter only unread notifications"),
    notification_type: str | None = Query(
        None, description="APPROVAL, TASK, LEAVE, TOUR, SYSTEM"
    ),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[NotificationResponse]:
    """Get list of user notifications."""
    service = NotificationService(db)
    return service.list_notifications(
        user=current_user,
        unread_only=unread_only,
        notification_type=notification_type,
        skip=skip,
        limit=limit,
    )


@router.post(
    "",
    response_model=NotificationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create or trigger a notification",
)
def create_notification(
    payload: NotificationCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationResponse:
    """Create a notification."""
    service = NotificationService(db)
    return service.create_notification(payload)


@router.post(
    "/{notification_id}/read",
    response_model=NotificationResponse,
    summary="Mark single notification as read",
)
def mark_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationResponse:
    """Mark a notification as read."""
    service = NotificationService(db)
    return service.mark_as_read(current_user.id, notification_id)


@router.post(
    "/read-all",
    summary="Mark all notifications as read",
)
def mark_all_read(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    """Mark all unread notifications read."""
    service = NotificationService(db)
    return service.mark_all_as_read(current_user.id)


@router.delete(
    "/{notification_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a notification from my list",
)
def delete_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Hide it from the caller's list; the record is kept."""
    service = NotificationService(db)
    service.delete_notification(current_user.id, notification_id)


@router.post(
    "/device-token",
    response_model=DeviceTokenResponse,
    summary="Register push notification device token",
)
def register_device_token(
    payload: DeviceTokenRegisterRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeviceTokenResponse:
    """Register device token for push notifications."""
    service = NotificationService(db)
    return service.register_device_token(current_user, payload)


@router.post(
    "/device-token/unregister",
    summary="Stop push notifications to this phone",
)
def unregister_device_token(
    payload: DeviceTokenUnregisterRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    """Switch off the caller's own push token (the app calls this at logout)."""
    return NotificationService(db).unregister_device_token(current_user.id, payload.token)


@router.post(
    "/broadcast",
    summary="Broadcast announcement notification to field employees",
)
def broadcast_notification(
    payload: NotificationBroadcastRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, str | int]:
    """Broadcast an alert to field staff."""
    role_code = (current_user.role.code if current_user.role else "MR").upper()
    if role_code not in ("ADMIN", "ERP ADMIN", "MANAGER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Broadcasting notifications is restricted to Manager and Admin roles.",
        )
    sent = BroadcastService(db).send_to_role(
        current_user,
        title=payload.title,
        body=payload.body,
        category=payload.notification_type,
        role=payload.target_role,
    )
    return {
        "sent_count": sent,
        "target_role": payload.target_role,
        "title": payload.title,
        "message": f"Successfully broadcast notification to {sent} employees.",
    }


@router.get(
    "/broadcast-options",
    response_model=BroadcastOptionsResponse,
    summary="Audiences and categories the caller may use",
)
def broadcast_options(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BroadcastOptionsResponse:
    """What the send form should offer this Admin or Manager."""
    return BroadcastService(db).options(current_user)


@router.post(
    "/broadcasts/preview",
    response_model=BroadcastPreviewResponse,
    summary="Count the people an announcement would reach",
)
def preview_broadcast(
    payload: BroadcastAudience,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BroadcastPreviewResponse:
    """Nothing is sent or stored."""
    return BroadcastService(db).preview(current_user, payload)


@router.post(
    "/broadcasts",
    response_model=BroadcastResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Send an announcement",
    responses={200: {"model": BroadcastResponse, "description": "Already sent earlier with the same client_uuid"}},
)
def send_broadcast(
    payload: BroadcastCreate,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BroadcastResponse:
    """Admin: anyone. Manager: their own reporting subtree, never marked important."""
    sent = BroadcastService(db).send(current_user, payload)
    if sent.duplicate:
        response.status_code = status.HTTP_200_OK
    return sent


@router.get("/broadcasts", response_model=BroadcastPage, summary="Sent announcements")
def list_broadcasts(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BroadcastPage:
    """Admin: all of them. Manager: the ones they sent."""
    return BroadcastService(db).history(current_user, skip, limit)


@router.get("/broadcasts/{broadcast_id}", response_model=BroadcastResponse, summary="One sent announcement")
def get_broadcast(
    broadcast_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> BroadcastResponse:
    """With its current read count."""
    return BroadcastService(db).get(current_user, broadcast_id)


# Last on purpose: "/{notification_id}" would otherwise catch the fixed paths above.
@router.get("/{notification_id}", response_model=NotificationResponse, summary="Get one of my notifications")
def get_notification(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> NotificationResponse:
    """The caller's own notification, with what it opens and whether they may act on it."""
    return NotificationService(db).get_notification(current_user, notification_id)
