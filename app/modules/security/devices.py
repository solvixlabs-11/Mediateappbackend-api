"""Device registration and the per-role active-device policy."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.modules.auth.models import RefreshToken
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.security.models import DeviceRegistration
from app.modules.users.models import User

ACTIVE_DEVICE_MESSAGE = (
    "Your account is already logged in on another device. Please log out from your previous device "
    "before signing in here. If you cannot access your previous device, contact your administrator."
)


class DeviceService:
    """Registers devices at login and enforces blocking plus the active-device limit."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def register_for_login(
        self,
        user: User,
        info,
        *,
        ip_address: str | None,
        request_id: str | None = None,
    ) -> DeviceRegistration:
        """Create/update the registration; raise 403 if the admin blocked this device."""
        now = datetime.now(UTC)
        device = (
            self.db.query(DeviceRegistration)
            .filter(
                DeviceRegistration.user_id == user.id,
                DeviceRegistration.device_id == info.device_id,
                DeviceRegistration.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if device is None:
            device = DeviceRegistration(
                user_id=user.id,
                device_id=info.device_id,
                status="ACTIVE",
                first_seen_at=now,
                last_seen_at=now,
            )
            self.db.add(device)
            known_before = self.db.query(DeviceRegistration.id).filter(
                DeviceRegistration.user_id == user.id, DeviceRegistration.is_deleted == False  # noqa: E712
            ).count()
            SecurityEventService.record(
                self.db,
                sec_events.DEVICE_REGISTERED,
                risk="MEDIUM" if known_before else "LOW",
                user_id=user.id,
                device_id=info.device_id,
                ip_address=ip_address,
                request_id=request_id,
                description="New device registered for user",
                metadata={"platform": info.platform, "model": info.model, "app_version": info.app_version},
            )
        device.platform = info.platform or device.platform
        device.model = info.model or device.model
        device.os_version = info.os_version or device.os_version
        device.app_version = info.app_version or device.app_version
        device.last_seen_at = now
        device.last_ip = ip_address
        self.db.flush()

        if device.status == "BLOCKED":
            SecurityEventService.record(
                self.db,
                sec_events.DEVICE_BLOCKED_LOGIN,
                risk="HIGH",
                user_id=user.id,
                device_id=info.device_id,
                ip_address=ip_address,
                request_id=request_id,
                description="Login attempt from a blocked device",
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This device has been blocked. Contact your administrator.",
            )
        return device

    def sweep_expired(self, user_id: int, now: datetime) -> None:
        """Revoke this user's expired-but-unrevoked mobile tokens so they can never hold the device slot."""
        self.db.query(RefreshToken).filter(
            RefreshToken.user_id == user_id,
            RefreshToken.is_revoked == False,  # noqa: E712
            RefreshToken.device_id.isnot(None),
            RefreshToken.expires_at <= now,
        ).update({"is_revoked": True}, synchronize_session=False)
        self.db.flush()

    def other_active_session(self, user_id: int, now: datetime) -> RefreshToken | None:
        """The user's live mobile session, if any (valid, unrevoked, unexpired)."""
        return (
            self.db.query(RefreshToken)
            .filter(
                RefreshToken.user_id == user_id,
                RefreshToken.is_revoked == False,  # noqa: E712
                RefreshToken.device_id.isnot(None),
                RefreshToken.expires_at > now,
            )
            .first()
        )

    def reject_if_logged_in_elsewhere(
        self,
        user: User,
        info,
        *,
        ip_address: str | None,
        request_id: str | None = None,
    ) -> None:
        """Single active device: refuse a new mobile login while another session is live.

        No exception is made for "the same device": an app reinstall or cleared app data produces a new
        client-side id, and the server cannot tell a re-install from a second phone, so any live session
        blocks the login until the user logs out or an Admin revokes it.
        """
        now = datetime.now(UTC)
        self.sweep_expired(user.id, now)
        live = self.other_active_session(user.id, now)
        if live is None:
            return
        SecurityEventService.record(
            self.db,
            sec_events.LOGIN_BLOCKED_ACTIVE_DEVICE,
            risk="HIGH",
            user_id=user.id,
            device_id=info.device_id,
            ip_address=ip_address,
            request_id=request_id,
            description="Login refused: the account already has an active session on another device",
            metadata={"active_session_device": live.device_id},
        )
        self.db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ACTIVE_DEVICE_MESSAGE)
