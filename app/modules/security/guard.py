"""Submission guard: blocks attendance/visit submissions from blocked or high-risk devices."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.security.models import DeviceRegistration
from app.modules.users.models import User

POSTURE_MAX_AGE = timedelta(hours=12)

# Build metadata appended to the stored app version of a debuggable build (semver build metadata).
DEBUG_BUILD_SUFFIX = "+debug"

_MESSAGES = {
    "DEVICE_BLOCKED": "This device has been blocked by your administrator.",
    "DEVELOPER_OPTIONS_ENABLED": "Turn off Developer Options on this phone to continue.",
    "ROOTED_DEVICE": "This device is rooted and cannot be used for field submissions.",
    "EMULATOR": "Emulators cannot be used for field submissions.",
    "INTEGRITY_FAILED": "This device or app failed an integrity check.",
    "MOCK_LOCATION_ENABLED": "A mock/fake location app is active on this phone. Turn it off to continue.",
}


def is_debug_build(device: DeviceRegistration | None) -> bool:
    return bool(device and device.app_version and device.app_version.endswith(DEBUG_BUILD_SUFFIX))


def debug_overrides_allowed() -> bool:
    """Debug-build exemptions are a development convenience and never apply on a production server."""
    s = get_settings()
    return s.ENVIRONMENT != "production" and s.ALLOW_DEBUG_BUILD_OVERRIDES


def mock_location_action(db: Session) -> str:
    from app.modules.settings.service import SettingsService  # local import: avoid an import cycle

    value = SettingsService(db).get_setting_value("gps.mock_location_action", "FLAG")
    return str(value or "FLAG").upper().strip()


@dataclass
class PostureVerdict:
    problems: list[tuple[str, str]] = field(default_factory=list)  # (code, policy BLOCK|FLAG)

    @property
    def blocking(self) -> list[str]:
        return [code for code, policy in self.problems if policy == "BLOCK"]

    @property
    def flagged(self) -> list[str]:
        return [code for code, policy in self.problems if policy != "BLOCK"]


def evaluate_device_posture(
    db: Session, device: DeviceRegistration | None, *, require_fresh: bool = True
) -> PostureVerdict:
    """The single place that turns a device's reported posture into BLOCK/FLAG decisions.

    Used both by the submission guard and by the policy the app shows to the user, so the app's warning
    and the server's decision always agree.
    """
    verdict = PostureVerdict()
    if device is None:
        return verdict
    s = get_settings()
    if device.status == "BLOCKED":
        verdict.problems.append(("DEVICE_BLOCKED", "BLOCK"))

    reported = device.security_reported_at
    if reported is not None:
        reported = reported if reported.tzinfo else reported.replace(tzinfo=UTC)
    fresh = reported is not None and datetime.now(UTC) - reported <= POSTURE_MAX_AGE
    if require_fresh and not fresh:
        return verdict

    exempt = is_debug_build(device) and debug_overrides_allowed()
    if device.developer_options and s.DEVELOPER_OPTIONS_POLICY != "OFF":
        verdict.problems.append(("DEVELOPER_OPTIONS_ENABLED", "FLAG" if exempt else s.DEVELOPER_OPTIONS_POLICY))
    if device.is_rooted and s.ROOT_POLICY != "OFF":
        verdict.problems.append(("ROOTED_DEVICE", s.ROOT_POLICY))
    if device.is_emulator and s.EMULATOR_POLICY != "OFF":
        verdict.problems.append(("EMULATOR", "FLAG" if exempt else s.EMULATOR_POLICY))
    if device.integrity_verdict in ("FAILED", "UNTRUSTED"):
        verdict.problems.append(("INTEGRITY_FAILED", "BLOCK"))
    if device.mock_location_enabled:
        verdict.problems.append(("MOCK_LOCATION_ENABLED", "BLOCK" if mock_location_action(db) == "BLOCK" else "FLAG"))
    return verdict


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
    verdict = evaluate_device_posture(db, device)
    if not verdict.problems:
        return

    blocking = verdict.blocking
    codes = ", ".join(code for code, _ in verdict.problems)
    SecurityEventService.record(
        db,
        sec_events.SUBMISSION_BLOCKED_DEVICE,
        risk="HIGH" if blocking else "MEDIUM",
        user_id=user.id,
        device_id=device_id,
        ip_address=getattr(user, "request_ip", None),
        request_id=getattr(user, "request_id", None),
        description=f"{action} {'blocked' if blocking else 'flagged'} due to device posture: {codes}",
        metadata={
            "action": action,
            "codes": [c for c, _ in verdict.problems],
            "debug_build": is_debug_build(device),
        },
    )
    db.commit()
    if blocking:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=_MESSAGES.get(blocking[0], "This device is not allowed to submit."),
            headers={"X-Error-Code": f"DEVICE_{blocking[0]}"},
        )
