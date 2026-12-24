"""Pydantic schemas for notifications and device push tokens."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_serializer,
    model_validator,
)

from app.modules.notifications.catalog import ANNOUNCEMENT, BROADCAST_CATEGORIES
from app.modules.notifications.text import BROADCAST_BODY_LIMIT, TITLE_LIMIT, clean_text

# Hindi, English or mixed text. Cleaned before the length is checked; too long is an error, never a silent cut.
MessageText = Annotated[str, BeforeValidator(lambda v: clean_text(v) if isinstance(v, str) else v)]


def _utc(value: datetime) -> datetime:
    """Stored times are naive UTC; send them marked UTC (``...Z``) so no client reads them as local time."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class NotificationCreate(BaseModel):
    """Payload to trigger a notification."""

    user_id: int
    title: MessageText = Field(..., min_length=2, max_length=TITLE_LIMIT)
    body: MessageText = Field(..., min_length=2)
    notification_type: str = Field(default="SYSTEM", max_length=50)
    reference_id: str | None = Field(default=None, max_length=100)


class NotificationBroadcastRequest(BaseModel):
    """Payload of the older role-wide announcement endpoint."""

    title: MessageText = Field(..., min_length=2, max_length=TITLE_LIMIT)
    body: MessageText = Field(..., min_length=2)
    notification_type: str = Field(default="ANNOUNCEMENT", max_length=50)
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


class NotificationTarget(BaseModel):
    """What tapping the notification opens. The server decides, so web and mobile always agree."""

    screen: str = Field(description="LEAVE_APPROVAL, MY_LEAVES, TEAM_TOUR_PLAN, MY_TOUR_PLAN, AREA_REQUEST, "
                        "CHANGE_REQUEST, TASK, HOME, RECORD, MEETING, CUSTOMER, CUSTOMER_LIST or SECURITY")
    entity_type: str | None = Field(default=None, description="For example DOCTOR, or VISIT for a record")
    entity_id: int | None = None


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
    target: NotificationTarget | None = Field(default=None, description="null: nothing to open beyond the message")

    @field_serializer("created_at", "read_at")
    def _as_utc(self, value: datetime | None) -> datetime | None:
        return None if value is None else _utc(value)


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


class DeviceTokenUnregisterRequest(BaseModel):
    """The push token this phone registered."""

    token: str = Field(..., min_length=10, max_length=255)


class BroadcastAudience(BaseModel):
    """Who should receive an announcement. A Manager may use TEAM and USERS, inside their own team only."""

    audience_type: Literal["ALL", "ROLE", "TEAM", "USERS"]
    role: Literal["MR", "MANAGER", "ADMIN"] | None = None
    manager_id: int | None = Field(default=None, description="TEAM: whose team (default for a Manager: their own)")
    user_ids: list[int] | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _complete(self) -> BroadcastAudience:
        if self.audience_type == "ROLE" and not self.role:
            raise ValueError("Choose a role.")
        if self.audience_type == "USERS" and not self.user_ids:
            raise ValueError("Choose at least one person.")
        return self


class BroadcastCreate(BroadcastAudience):
    """An announcement in Hindi, English or both."""

    client_uuid: UUID = Field(description="New for each announcement, the same when retrying it: it is sent only once")
    title: MessageText = Field(..., min_length=2, max_length=TITLE_LIMIT)
    body: MessageText = Field(..., min_length=2, max_length=BROADCAST_BODY_LIMIT)
    category: str = Field(default=ANNOUNCEMENT, description="One of GET /notifications/broadcast-options")
    is_important: bool = Field(default=False, description="Admin only: also push it to phones (once push is on)")

    @model_validator(mode="after")
    def _known_category(self) -> BroadcastCreate:
        if self.category not in BROADCAST_CATEGORIES:
            raise ValueError("Unknown category.")
        return self


class BroadcastPreviewResponse(BaseModel):
    recipient_count: int


class BroadcastOption(BaseModel):
    value: str
    label: str


class BroadcastOptionsResponse(BaseModel):
    """Everything the send form offers this user."""

    audience_types: list[BroadcastOption]
    roles: list[BroadcastOption]
    categories: list[BroadcastOption]
    can_mark_important: bool
    team_size: int | None = Field(default=None, description="A Manager's own team; null for an Admin")
    title_max_length: int
    body_max_length: int


class BroadcastResponse(BaseModel):
    """A sent announcement."""

    id: int
    client_uuid: str
    sender_id: int
    sender_name: str | None = None
    audience_type: str
    audience_value: str | None = None
    title: str
    body: str
    category: str
    is_important: bool
    recipient_count: int
    read_count: int = 0
    created_at: datetime
    duplicate: bool = Field(default=False, description="True when this request had already been sent before")

    @field_serializer("created_at")
    def _as_utc(self, value: datetime) -> datetime:
        return _utc(value)


class BroadcastPage(BaseModel):
    total: int
    items: list[BroadcastResponse]
