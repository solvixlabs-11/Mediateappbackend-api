"""Submission guard: blocks attendance/visit submissions from blocked or high-risk devices."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.security.models import DeviceRegistration
from app.modules.users.models import User

POSTURE_MAX_AGE = timedelta(hours=12)

_MESSAGES = {
    "DEVICE_BLOCKED": "This device has been blocked by your administrator.",
    "DEVELOPER_OPTIONS_ENABLED": "Turn off Developer Options on this phone to continue.",
    "ROOTED_DEVICE": "This device is rooted and cannot be used for field submissions.",
    "EMULATOR": "Emulators cannot be used for field submissions.",
    "INTEGRITY_FAILED": "This device or app failed an integrity check.",
}


def enforce_device_posture(db: Session, user: User, action: str) -> None:
    """Raise 403 when the signed-in device is blocked or reports a posture the policy forbids.

    The posture is *client reported*, so a modified app can hide it; the server therefore treats it as one
    signal among several (GPS plausibility, integrity verdicts). Requests that carry no device identity
    (older clients) are not blocked; only the GPS engine applies to them.
    """
    device_id = getattr(user, "session_device_id", None)
    if not device_id:
        return
    device = (
        db.query(DeviceRegistration)
        .filter(
            DeviceRegistration.user_id == user.id,
            DeviceRegistration.device_id == device_id,
            DeviceRegistration.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if device is None:
        return

    s = get_settings()
    problems: list[tuple[str, str]] = []  # (code, policy)
    if device.status == "BLOCKED":
        problems.append(("DEVICE_BLOCKED", "BLOCK"))
    reported = device.security_reported_at
    if reported is not None:
        reported = reported if reported.tzinfo else reported.replace(tzinfo=UTC)
    if reported is not None and datetime.now(UTC) - reported <= POSTURE_MAX_AGE:
        if device.developer_options and s.DEVELOPER_OPTIONS_POLICY != "OFF":
            problems.append(("DEVELOPER_OPTIONS_ENABLED", s.DEVELOPER_OPTIONS_POLICY))
        if device.is_rooted and s.ROOT_POLICY != "OFF":
            problems.append(("ROOTED_DEVICE", s.ROOT_POLICY))
        if device.is_emulator and s.EMULATOR_POLICY != "OFF":
            problems.append(("EMULATOR", s.EMULATOR_POLICY))
        if device.integrity_verdict in ("FAILED", "UNTRUSTED"):
            problems.append(("INTEGRITY_FAILED", "BLOCK"))

    if not problems:
        return

    blocking = [code for code, policy in problems if policy == "BLOCK"]
    codes = ", ".join(code for code, _ in problems)
    SecurityEventService.record(
        db,
        sec_events.SUBMISSION_BLOCKED_DEVICE,
        risk="HIGH" if blocking else "MEDIUM",
        user_id=user.id,
        device_id=device_id,
        ip_address=getattr(user, "request_ip", None),
        request_id=getattr(user, "request_id", None),
        description=f"{action} {'blocked' if blocking else 'flagged'} due to device posture: {codes}",
        metadata={"action": action, "codes": [c for c, _ in problems]},
    )
    db.commit()
    if blocking:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_MESSAGES.get(blocking[0], "This device is not allowed to submit."),
            headers={"X-Error-Code": f"DEVICE_{blocking[0]}"},
        )
