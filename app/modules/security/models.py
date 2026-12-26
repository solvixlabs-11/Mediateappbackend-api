"""Security persistence: registered devices, hash-chained security events and GPS evidence."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin

_ID = BigInteger().with_variant(Integer, "sqlite")


def _now() -> datetime:
    return datetime.now(UTC)


class DeviceRegistration(Base, StandardAuditMixin):
    """A mobile device an employee has signed in from, with its last reported security posture."""

    __tablename__ = "device_registrations"
    __table_args__ = (UniqueConstraint("user_id", "device_id", name="uq_device_user_device"),)

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    device_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    platform: Mapped[str | None] = mapped_column(String(20), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    os_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    app_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Client-reported Android versionCode: for version statistics only, never for access decisions
    app_version_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="ACTIVE", nullable=False, index=True)  # ACTIVE | BLOCKED
    blocked_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    last_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)

    # Last client-reported posture (a risk signal: a modified app can lie, so the server never relies on it alone)
    developer_options: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_rooted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_emulator: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    debugger_attached: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    mock_location_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    integrity_verdict: Mapped[str | None] = mapped_column(String(40), nullable=True)
    security_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SecurityEvent(Base):
    """Append-only, hash-chained security event (tamper evident; no update/delete API exists)."""

    __tablename__ = "security_events"
    __table_args__ = (
        Index("ix_security_events_type_time", "event_type", "created_at"),
        Index("ix_security_events_user_time", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    risk_level: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # LOW MEDIUM HIGH CRITICAL
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False, index=True)
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class GpsEvidence(Base):
    """Every GPS reading evaluated for attendance/visits, with the server's decision and reasons."""

    __tablename__ = "gps_evidence"
    __table_args__ = (Index("ix_gps_evidence_user_time", "user_id", "server_timestamp"),)

    id: Mapped[int] = mapped_column(_ID, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)  # ATTENDANCE_IN | ATTENDANCE_OUT | VISIT
    entity_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    entity_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    accuracy_m: Mapped[float | None] = mapped_column(Float, nullable=True)
    client_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    server_timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False, index=True)
    mock_flag: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    provider: Mapped[str | None] = mapped_column(String(30), nullable=True)
    speed_kmh: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    decision: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # ALLOW | FLAG | BLOCK
    risk_level: Mapped[str] = mapped_column(String(10), nullable=False)
    reasons: Mapped[str | None] = mapped_column(String(500), nullable=True)  # comma separated codes
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
