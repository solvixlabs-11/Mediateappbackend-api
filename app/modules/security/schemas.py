"""Pydantic schemas for the security monitoring API."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SecurityEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: str
    event_type: str
    risk_level: str
    user_id: int | None = None
    user_name: str | None = None
    device_id: str | None = None
    ip_address: str | None = None
    request_id: str | None = None
    description: str
    metadata: dict[str, Any] | None = None
    created_at: dt.datetime


class SecurityEventPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[SecurityEventOut]


class GpsEvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    user_name: str | None = None
    device_id: str | None = None
    kind: str
    entity_type: str | None = None
    entity_id: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    accuracy_m: float | None = None
    client_timestamp: dt.datetime | None = None
    server_timestamp: dt.datetime
    mock_flag: bool
    provider: str | None = None
    speed_kmh: float | None = None
    distance_km: float | None = None
    decision: str
    risk_level: str
    reasons: list[str] = []
    ip_address: str | None = None

    @field_validator("reasons", mode="before")
    @classmethod
    def split_reasons(cls, v: Any) -> Any:
        if v is None or v == "":
            return []
        if isinstance(v, str):
            return [r for r in v.split(",") if r]
        return v


class GpsEvidencePage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[GpsEvidenceOut]


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    user_name: str | None = None
    device_id: str
    platform: str | None = None
    model: str | None = None
    os_version: str | None = None
    app_version: str | None = None
    status: str
    blocked_reason: str | None = None
    first_seen_at: dt.datetime
    last_seen_at: dt.datetime
    last_ip: str | None = None
    developer_options: bool
    is_rooted: bool
    is_emulator: bool
    debugger_attached: bool
    mock_location_enabled: bool
    integrity_verdict: str | None = None
    security_reported_at: dt.datetime | None = None


class DevicePage(BaseModel):
    total: int
    items: list[DeviceOut]


class BlockDeviceRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=255)


class DeviceStatusReport(BaseModel):
    """Posture reported by the mobile app. A modified app can lie, so this is a signal, not proof."""

    developer_options: bool = False
    is_rooted: bool = False
    is_emulator: bool = False
    debugger_attached: bool = False
    mock_location_enabled: bool = False
    usb_debugging: bool = False
    debug_build: bool = Field(
        default=False,
        description="True for a debuggable (developer) build. Honoured only on non-production servers.",
    )
    app_version: str | None = Field(default=None, max_length=40)
    app_version_code: int | None = Field(default=None, description="Installed Android versionCode (statistics only)")
    os_version: str | None = Field(default=None, max_length=40)

    @field_validator("app_version_code", mode="before")
    @classmethod
    def ignore_unusable_code(cls, v: Any) -> int | None:
        """A bad versionCode is dropped, not refused: it must never stop the security posture from being recorded."""
        return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 2_100_000_000 else None


class DevicePolicy(BaseModel):
    """Policy the mobile app should apply before allowing sensitive actions."""

    developer_options_policy: str
    root_policy: str
    emulator_policy: str
    gps_enforcement_mode: str
    gps_max_accuracy_m: float
    max_active_devices: int = 1
    device_blocked: bool = False
    submissions_allowed: bool = True
    blocking_reasons: list[str] = []
    # Posture problems that are recorded for review but do not block (policy FLAG).
    flagged_reasons: list[str] = []
    # True when this server exempts debug builds (never in production).
    debug_overrides_allowed: bool = False
    # Admin setting gps.mock_location_action: FLAG (record) or BLOCK (refuse) mocked GPS readings.
    mock_location_action: str = "FLAG"


class ActiveSessionOut(BaseModel):
    """A user's live session (phone or browser). Never contains tokens or token hashes."""

    session_id: str
    user_id: int
    user_name: str
    reg_code: str | None = None
    role: str
    device_id: str | None = None
    platform: str | None = None
    model: str | None = None
    os_version: str | None = None
    app_version: str | None = None
    ip_address: str | None = None
    signed_in_at: dt.datetime | None = None
    last_used_at: dt.datetime | None = None
    expires_at: dt.datetime | None = None


class ActiveSessionPage(BaseModel):
    total: int
    items: list[ActiveSessionOut]


class SecuritySummary(BaseModel):
    window_hours: int
    total_events: int
    by_risk: dict[str, int]
    by_type: dict[str, int]
    blocked_devices: int
    devices_with_developer_options: int
    gps_blocked: int
    gps_flagged: int
    active_sessions: int
    recent_critical: list[SecurityEventOut]


class ChainVerification(BaseModel):
    valid: bool
    checked: int
    first_invalid_id: int | None = None
    reason: str | None = None


def decode_metadata(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except ValueError:
        return None
