"""Device registration and the per-role active-device policy."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.models import RefreshToken
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.security.models import DeviceRegistration
from app.modules.users.models import User


def device_limit_for(role_code: str | None) -> int:
    """Max simultaneously signed-in devices for a role (MR is tied to a single device by default)."""
    s = get_settings()
    return s.MAX_ACTIVE_DEVICES_MR if role_code == "MR" else s.MAX_ACTIVE_DEVICES_OTHER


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

    def enforce_device_limit(
        self,
        user: User,
        current_device_id: str,
        *,
        ip_address: str | None,
        request_id: str | None = None,
    ) -> int:
        """If the user has more signed-in devices than allowed, sign out the least recently used others.

        Returns the number of sessions revoked. Replacement (rather than refusal) means a lost phone never
        locks a rep out, while the change is still recorded as a HIGH-risk DEVICE_CHANGED event.
        """
        limit = device_limit_for(user.role.code if user.role else None)
        now = datetime.now(UTC)
        active = (
            self.db.query(RefreshToken)
            .filter(
                RefreshToken.user_id == user.id,
                RefreshToken.is_revoked == False,  # noqa: E712
                RefreshToken.expires_at > now,
                RefreshToken.device_id.isnot(None),
                RefreshToken.device_id != current_device_id,
            )
            .all()
        )
        by_device: dict[str, list[RefreshToken]] = {}
        for tok in active:
            by_device.setdefault(tok.device_id, []).append(tok)  # type: ignore[arg-type]
        allowed_others = max(limit - 1, 0)
        if len(by_device) <= allowed_others:
            return 0

        def last_used(tokens: list[RefreshToken]) -> datetime:
            stamps = [(t.last_used_at or t.created_at) for t in tokens]
            stamps = [s if s.tzinfo else s.replace(tzinfo=UTC) for s in stamps if s]
            return max(stamps) if stamps else datetime.min.replace(tzinfo=UTC)

        ordered = sorted(by_device.items(), key=lambda kv: last_used(kv[1]))  # oldest first
        to_drop = ordered[: len(by_device) - allowed_others]
        revoked = 0
        for dev_id, tokens in to_drop:
            for tok in tokens:
                tok.is_revoked = True
                revoked += 1
            SecurityEventService.record(
                self.db,
                sec_events.DEVICE_CHANGED,
                risk="HIGH",
                user_id=user.id,
                device_id=dev_id,
                ip_address=ip_address,
                request_id=request_id,
                description="Signed out an older device because the per-role device limit was reached",
                metadata={"limit": limit, "new_device": current_device_id},
            )
        self.db.flush()
        return revoked
