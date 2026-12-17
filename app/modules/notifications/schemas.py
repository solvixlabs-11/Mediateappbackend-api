"""Pydantic schemas for notifications and device push tokens."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer


class NotificationCreate(BaseModel):
    """Payload to trigger a notification."""

    user_id: int
    title: str = Field(..., min_length=2, max_length=150)
    body: str = Field(..., min_length=2)
    notification_type: str = Field(default="SYSTEM")
    reference_id: str | None = None


class NotificationBroadcastRequest(BaseModel):
    """Payload to broadcast an announcement to multiple employees."""

    title: str = Field(..., min_length=2, max_length=150)
    body: str = Field(..., min_length=2)
    notification_type: str = Field(default="ANNOUNCEMENT")
    target_role: str = Field(default="ALL", description="'ALL', 'MR', 'MANAGER', 'ADMIN'")


class NotificationActionField(BaseModel):
    """One labelled detail line of the request a notification is about."""

    label: str
    value: str


class NotificationAction(BaseModel):
    """The approval a notification is about, worked out by the server for the signed-in user.

    ``can_act`` is true only while the request is still PENDING and this user is allowed to decide it, so the
    app never has to guess who may approve. ``entity_id`` is what the decision call needs: the approval-request id
    for ``LEAVE``, the plan id for ``TOURPLAN``, the change-request id for ``CHANGE_REQUEST``.
    """

    kind: Literal["LEAVE", "TOURPLAN", "CHANGE_REQUEST", "AREA_REQUEST"]
    role: Literal["APPROVER", "REQUESTER"]
    entity_id: int
    status: str = Field(description="PENDING, APPROVED, REJECTED, RETURNED, CANCELLED or CLOSED (superseded)")
    can_act: bool = False
    label: str
    requester_name: str | None = None
    fields: list[NotificationActionField] = Field(default_factory=list)


class NotificationResponse(BaseModel):
    """Notification entity representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    title: str
    body: str
    notification_type: str
    reference_id: str | None = None
    is_read: bool
    read_at: datetime | None = None
    created_at: datetime
    action: NotificationAction | None = None

    @field_serializer("created_at")
    def _created_utc(self, value: datetime) -> datetime:
        """Stored times are naive UTC; send them marked UTC (``...Z``) so no client reads them as local time."""
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    @field_serializer("read_at")
    def _read_utc(self, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class NotificationSummaryResponse(BaseModel):
    """Unread badge counter."""

    model_config = ConfigDict(from_attributes=True)

    unread_count: int = 0
    total_count: int = 0


class DeviceTokenRegisterRequest(BaseModel):
    """Payload to register an FCM/APNS/Expo push notification token."""

    token: str = Field(..., min_length=10, max_length=255)
    platform: str = Field(default="ANDROID", description="ANDROID, IOS, WEB")


class DeviceTokenResponse(BaseModel):
    """Device token representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    token: str
    platform: str
    is_active: bool
    created_at: datetime
