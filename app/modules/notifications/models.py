"""SQLAlchemy models for in-app notifications, announcements, push device tokens and push deliveries.

The database must be at migration ``g3c4d5e6f7a8`` or later: on an older one the inbox fails.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Unicode,
    UnicodeText,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.modules.notifications.text import BROADCAST_TITLE_COLUMN, TITLE_COLUMN
from app.modules.users.models import User


class NotificationBroadcast(Base):
    """One announcement as it was sent. Its recipients are the ``notifications`` rows pointing here."""

    __tablename__ = "notification_broadcasts"
    # the sender's app sends the same UUID again when it retries, so a double tap can never send twice
    __table_args__ = (Index("ux_notification_broadcasts_sender_uuid", "sender_id", "client_uuid", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_uuid: Mapped[str] = mapped_column(String(36), nullable=False)
    sender_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=False)
    audience_type: Mapped[str] = mapped_column(String(20), nullable=False)  # ALL, ROLE, TEAM, USERS
    audience_value: Mapped[str | None] = mapped_column(String(50), nullable=True)  # role code or Manager id
    title: Mapped[str] = mapped_column(Unicode(BROADCAST_TITLE_COLUMN), nullable=False)
    body: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    is_important: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"), nullable=False)
    recipient_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class Notification(Base):
    """In-app user notification item."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=False, index=True
    )
    # NVARCHAR: Hindi and English
    title: Mapped[str] = mapped_column(Unicode(TITLE_COLUMN), nullable=False)
    body: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    notification_type: Mapped[str] = mapped_column(
        String(50), default="SYSTEM", nullable=False, index=True
    )  # see catalog.py
    reference_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, nullable=False, index=True
    )
    # "{type}|{reference_id}" for events; NULL for rows older than this column and for free-form messages
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # Set when the user removes it from their list; the row and its duplicate protection stay
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    broadcast_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("notification_broadcasts.id", ondelete="NO ACTION"), nullable=True, index=True
    )

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])

    __table_args__ = (
        # One notification per person per event, also when two requests raise it at the same moment
        Index(
            "ux_notifications_user_dedupe", "user_id", "dedupe_key", unique=True,
            sqlite_where=text("dedupe_key IS NOT NULL"), mssql_where=text("dedupe_key IS NOT NULL"),
        ),
        Index(
            "ix_notifications_inbox", "user_id", created_at.desc(),
            mssql_include=["is_read", "hidden_at", "notification_type"],
        ),
    )


class DeviceToken(Base):
    """Push notification device token registration."""

    __tablename__ = "device_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=False, index=True
    )
    token: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    platform: Mapped[str] = mapped_column(String(50), default="ANDROID", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    # The login session (JWT ``sid`` = refresh-token family) and phone (``did``) that registered the token
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deactivated_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


class NotificationDelivery(Base):
    """Push outbox and delivery log, one row per notification that may be pushed (see ``delivery.py``)."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (Index("ix_notification_deliveries_due", "status", "next_attempt_at"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    notification_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("notifications.id", ondelete="NO ACTION"), nullable=False, unique=True
    )
    device_token_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("device_tokens.id", ondelete="NO ACTION"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)  # PENDING SENDING SENT DELIVERED FAILED SKIPPED
    attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"), nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)  # stored just BEFORE the request to Expo
    receipt_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    expo_ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(255), nullable=True)  # never contains the push token
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
