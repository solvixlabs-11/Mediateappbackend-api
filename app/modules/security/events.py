"""Security event recording: append-only, hash-chained, secrets never stored."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.security.models import SecurityEvent

# --- event types -----------------------------------------------------------------------------
LOGIN_SUCCESS = "LOGIN_SUCCESS"
LOGIN_FAILED = "LOGIN_FAILED"
LOGIN_LOCKED = "LOGIN_LOCKED"
TOKEN_INVALID = "TOKEN_INVALID"
TOKEN_REUSE = "TOKEN_REUSE"
SESSION_REVOKED = "SESSION_REVOKED"
LOGOUT = "LOGOUT"
PASSWORD_CHANGE = "PASSWORD_CHANGE"
DEVICE_REGISTERED = "DEVICE_REGISTERED"
DEVICE_CHANGED = "DEVICE_CHANGED"
LOGIN_BLOCKED_ACTIVE_DEVICE = "LOGIN_BLOCKED_ACTIVE_DEVICE"
DEVICE_BLOCKED_LOGIN = "DEVICE_BLOCKED_LOGIN"
DEVICE_ACCESS_CHANGED = "DEVICE_ACCESS_CHANGED"
DEVELOPER_OPTIONS = "DEVELOPER_OPTIONS_ENABLED"
MOCK_LOCATION = "MOCK_LOCATION"
USB_DEBUGGING = "USB_DEBUGGING_ENABLED"
DEBUG_BUILD_IN_PRODUCTION = "DEBUG_BUILD_IN_PRODUCTION"
ROOT_DETECTED = "ROOT_DETECTED"
EMULATOR_DETECTED = "EMULATOR_DETECTED"
INTEGRITY_FAILED = "INTEGRITY_FAILED"
UNAUTHORIZED_ACCESS = "UNAUTHORIZED_ACCESS"
PERMISSION_DENIED = "PERMISSION_DENIED"
GPS_SUSPICIOUS = "GPS_SUSPICIOUS"
GPS_REJECTED = "GPS_REJECTED"
DUPLICATE_ATTENDANCE = "DUPLICATE_ATTENDANCE"
RATE_LIMITED = "RATE_LIMITED"
SUBMISSION_BLOCKED_DEVICE = "SUBMISSION_BLOCKED_DEVICE"
OFFLINE_PUNCH = "OFFLINE_PUNCH"

RISK_ORDER = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}

_SECRET_KEY_RE = re.compile(r"pass(word)?|secret|token|authorization|cookie|hash|jwt|api[_-]?key", re.I)
_MAX_VALUE_LEN = 300


def scrub(value: Any, depth: int = 0) -> Any:
    """Remove anything that looks like a credential and bound string sizes before persisting."""
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        return {
            str(k)[:60]: ("[REDACTED]" if _SECRET_KEY_RE.search(str(k)) else scrub(v, depth + 1))
            for k, v in list(value.items())[:40]
        }
    if isinstance(value, (list, tuple, set)):
        return [scrub(v, depth + 1) for v in list(value)[:40]]
    if isinstance(value, str):
        return value[:_MAX_VALUE_LEN]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:_MAX_VALUE_LEN]


def _canonical(event: dict[str, Any]) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=str)


def compute_hash(prev_hash: str | None, fields: dict[str, Any]) -> str:
    return hashlib.sha256(((prev_hash or "") + "|" + _canonical(fields)).encode("utf-8")).hexdigest()


def _hash_fields(e: SecurityEvent) -> dict[str, Any]:
    created = e.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return {
        "event_id": e.event_id,
        "event_type": e.event_type,
        "risk_level": e.risk_level,
        "user_id": e.user_id,
        "device_id": e.device_id,
        "ip": e.ip_address,
        "description": e.description,
        "metadata": e.metadata_json,
        "created_at": created.astimezone(UTC).isoformat(timespec="microseconds") if created else None,
    }


class SecurityEventService:
    """Writes and verifies security events."""

    @staticmethod
    def record(
        db: Session,
        event_type: str,
        *,
        risk: str = "LOW",
        user_id: int | None = None,
        device_id: str | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
        description: str,
        metadata: dict[str, Any] | None = None,
        commit: bool = False,
    ) -> SecurityEvent:
        last = db.query(SecurityEvent).order_by(SecurityEvent.id.desc()).first()
        event = SecurityEvent(
            event_id=str(uuid.uuid4()),
            event_type=event_type,
            risk_level=risk if risk in RISK_ORDER else "LOW",
            user_id=user_id,
            device_id=(device_id or None) and device_id[:64],
            ip_address=ip_address,
            request_id=request_id,
            description=description[:500],
            metadata_json=json.dumps(scrub(metadata), default=str) if metadata else None,
            created_at=datetime.now(UTC),
            prev_hash=last.event_hash if last else None,
            event_hash="",
        )
        event.event_hash = compute_hash(event.prev_hash, _hash_fields(event))
        db.add(event)
        db.flush()
        # lazy: notifications import users and settings, which must not load with the security core
        from app.modules.notifications.events import security_alert

        security_alert(db, event_type, event.risk_level, user_id)
        if commit:
            db.commit()
        return event

    @staticmethod
    def verify_chain(db: Session, limit: int = 5000) -> dict[str, Any]:
        """Recompute the most recent `limit` events' hashes; reports the first mismatch."""
        rows = db.query(SecurityEvent).order_by(SecurityEvent.id.desc()).limit(limit).all()
        rows.reverse()
        prev: str | None = None
        first = True
        for e in rows:
            if not first and e.prev_hash != prev:
                return {"valid": False, "checked": len(rows), "first_invalid_id": e.id, "reason": "chain link broken"}
            if compute_hash(e.prev_hash, _hash_fields(e)) != e.event_hash:
                return {"valid": False, "checked": len(rows), "first_invalid_id": e.id, "reason": "content modified"}
            prev = e.event_hash
            first = False
        return {"valid": True, "checked": len(rows), "first_invalid_id": None, "reason": None}
