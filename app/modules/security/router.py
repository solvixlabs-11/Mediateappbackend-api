"""Security monitoring and device-management API (admin) plus the device posture report (any user)."""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.dependencies import get_current_user, require_permission
from app.db.session import get_db
from app.modules.auth.models import RefreshToken
from app.modules.auth.schemas import MessageResponse
from app.modules.security import events as sec_events
from app.modules.security.events import RISK_ORDER, SecurityEventService
from app.modules.security.guard import (
    DEBUG_BUILD_SUFFIX,
    debug_overrides_allowed,
    evaluate_device_posture,
    is_debug_build,
    mock_location_action,
)
from app.modules.security.models import DeviceRegistration, GpsEvidence, SecurityEvent
from app.modules.security.schemas import (
    ActiveSessionOut,
    ActiveSessionPage,
    BlockDeviceRequest,
    ChainVerification,
    DeviceOut,
    DevicePage,
    DevicePolicy,
    DeviceStatusReport,
    GpsEvidenceOut,
    GpsEvidencePage,
    SecurityEventOut,
    SecurityEventPage,
    SecuritySummary,
    decode_metadata,
)
from app.modules.users.models import User

router = APIRouter(prefix="/security", tags=["Security"])

_read = require_permission("security:read")
_manage = require_permission("security:manage")


def _names(db: Session, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {u.id: u.full_name for u in db.query(User.id, User.full_name).filter(User.id.in_(ids)).all()}


def _event_out(e: SecurityEvent, names: dict[int, str]) -> SecurityEventOut:
    return SecurityEventOut(
        id=e.id,
        event_id=e.event_id,
        event_type=e.event_type,
        risk_level=e.risk_level,
        user_id=e.user_id,
        user_name=names.get(e.user_id) if e.user_id else None,
        device_id=e.device_id,
        ip_address=e.ip_address,
        request_id=e.request_id,
        description=e.description,
        metadata=decode_metadata(e.metadata_json),
        created_at=e.created_at,
    )


@router.get("/summary", response_model=SecuritySummary, summary="Security overview for the last N hours")
def summary(
    hours: int = Query(default=24, ge=1, le=24 * 30),
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> SecuritySummary:
    since = datetime.now(UTC) - timedelta(hours=hours)
    base = db.query(SecurityEvent).filter(SecurityEvent.created_at >= since)
    by_risk = dict.fromkeys(RISK_ORDER, 0)
    for risk, count in (
        db.query(SecurityEvent.risk_level, func.count())
        .filter(SecurityEvent.created_at >= since)
        .group_by(SecurityEvent.risk_level)
        .all()
    ):
        by_risk[risk] = count
    by_type = dict(db.query(SecurityEvent.event_type, func.count())
        .filter(SecurityEvent.created_at >= since)
        .group_by(SecurityEvent.event_type)
        .all())
    critical = (
        base.filter(SecurityEvent.risk_level.in_(["HIGH", "CRITICAL"]))
        .order_by(SecurityEvent.id.desc())
        .limit(10)
        .all()
    )
    names = _names(db, {e.user_id for e in critical if e.user_id})
    gps = dict(
        db.query(GpsEvidence.decision, func.count())
        .filter(GpsEvidence.server_timestamp >= since)
        .group_by(GpsEvidence.decision)
        .all()
    )
    return SecuritySummary(
        window_hours=hours,
        total_events=sum(by_risk.values()),
        by_risk=by_risk,
        by_type=by_type,
        blocked_devices=db.query(DeviceRegistration)
        .filter(DeviceRegistration.status == "BLOCKED", DeviceRegistration.is_deleted == False)  # noqa: E712
        .count(),
        devices_with_developer_options=db.query(DeviceRegistration)
        .filter(DeviceRegistration.developer_options == True, DeviceRegistration.is_deleted == False)  # noqa: E712
        .count(),
        gps_blocked=gps.get("BLOCK", 0),
        gps_flagged=gps.get("FLAG", 0),
        active_sessions=db.query(RefreshToken)
        .filter(
            RefreshToken.is_revoked == False,  # noqa: E712
            RefreshToken.expires_at > datetime.now(UTC),
        )
        .count(),
        recent_critical=[_event_out(e, names) for e in critical],
    )


@router.get("/events", response_model=SecurityEventPage, summary="Search security events")
def list_events(
    event_type: str | None = None,
    risk_level: str | None = Query(default=None, pattern="^(LOW|MEDIUM|HIGH|CRITICAL)$"),
    min_risk: str | None = Query(default=None, pattern="^(LOW|MEDIUM|HIGH|CRITICAL)$"),
    user_id: int | None = None,
    device_id: str | None = Query(default=None, max_length=64),
    date_from: dt.datetime | None = None,
    date_to: dt.datetime | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> SecurityEventPage:
    q = db.query(SecurityEvent)
    if event_type:
        q = q.filter(SecurityEvent.event_type == event_type)
    if risk_level:
        q = q.filter(SecurityEvent.risk_level == risk_level)
    if min_risk:
        q = q.filter(SecurityEvent.risk_level.in_([r for r, v in RISK_ORDER.items() if v >= RISK_ORDER[min_risk]]))
    if user_id:
        q = q.filter(SecurityEvent.user_id == user_id)
    if device_id:
        q = q.filter(SecurityEvent.device_id == device_id)
    if date_from:
        q = q.filter(SecurityEvent.created_at >= date_from)
    if date_to:
        q = q.filter(SecurityEvent.created_at <= date_to)
    total = q.count()
    rows = q.order_by(SecurityEvent.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    names = _names(db, {e.user_id for e in rows if e.user_id})
    return SecurityEventPage(
        total=total, page=page, page_size=page_size, items=[_event_out(e, names) for e in rows]
    )


@router.get("/events/verify-chain", response_model=ChainVerification, summary="Verify audit chain integrity")
def verify_chain(
    limit: int = Query(default=5000, ge=1, le=50000),
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> ChainVerification:
    return ChainVerification(**SecurityEventService.verify_chain(db, limit))


@router.get("/gps-evidence", response_model=GpsEvidencePage, summary="GPS evidence and server decisions")
def list_gps_evidence(
    user_id: int | None = None,
    decision: str | None = Query(default=None, pattern="^(ALLOW|FLAG|BLOCK)$"),
    kind: str | None = Query(default=None, pattern="^(ATTENDANCE_IN|ATTENDANCE_OUT|VISIT)$"),
    date_from: dt.datetime | None = None,
    date_to: dt.datetime | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> GpsEvidencePage:
    q = db.query(GpsEvidence)
    if user_id:
        q = q.filter(GpsEvidence.user_id == user_id)
    if decision:
        q = q.filter(GpsEvidence.decision == decision)
    if kind:
        q = q.filter(GpsEvidence.kind == kind)
    if date_from:
        q = q.filter(GpsEvidence.server_timestamp >= date_from)
    if date_to:
        q = q.filter(GpsEvidence.server_timestamp <= date_to)
    total = q.count()
    rows = q.order_by(GpsEvidence.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    names = _names(db, {r.user_id for r in rows})
    items = []
    for r in rows:
        out = GpsEvidenceOut.model_validate(r)
        out.user_name = names.get(r.user_id)
        items.append(out)
    return GpsEvidencePage(total=total, page=page, page_size=page_size, items=items)


@router.get("/devices", response_model=DevicePage, summary="Registered devices")
def list_devices(
    user_id: int | None = None,
    status_filter: str | None = Query(default=None, alias="status", pattern="^(ACTIVE|BLOCKED)$"),
    risky_only: bool = False,
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> DevicePage:
    q = db.query(DeviceRegistration).filter(DeviceRegistration.is_deleted == False)  # noqa: E712
    if user_id:
        q = q.filter(DeviceRegistration.user_id == user_id)
    if status_filter:
        q = q.filter(DeviceRegistration.status == status_filter)
    if risky_only:
        q = q.filter(
            (DeviceRegistration.developer_options == True)  # noqa: E712
            | (DeviceRegistration.is_rooted == True)  # noqa: E712
            | (DeviceRegistration.is_emulator == True)  # noqa: E712
            | (DeviceRegistration.mock_location_enabled == True)  # noqa: E712
        )
    rows = q.order_by(DeviceRegistration.last_seen_at.desc()).limit(500).all()
    names = _names(db, {r.user_id for r in rows})
    items = []
    for r in rows:
        out = DeviceOut.model_validate(r)
        out.user_name = names.get(r.user_id)
        items.append(out)
    return DevicePage(total=len(items), items=items)


def _get_device(db: Session, device_pk: int) -> DeviceRegistration:
    device = (
        db.query(DeviceRegistration)
        .filter(DeviceRegistration.id == device_pk, DeviceRegistration.is_deleted == False)  # noqa: E712
        .first()
    )
    if not device:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")
    return device


@router.post("/devices/{device_pk}/block", response_model=MessageResponse, summary="Block a device")
def block_device(
    device_pk: int,
    payload: BlockDeviceRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(_manage),
) -> MessageResponse:
    device = _get_device(db, device_pk)
    device.status = "BLOCKED"
    device.blocked_reason = payload.reason
    revoked = (
        db.query(RefreshToken)
        .filter(
            RefreshToken.user_id == device.user_id,
            RefreshToken.device_id == device.device_id,
            RefreshToken.is_revoked == False,  # noqa: E712
        )
        .update({"is_revoked": True})
    )
    SecurityEventService.record(
        db,
        sec_events.DEVICE_ACCESS_CHANGED,
        risk="HIGH",
        user_id=device.user_id,
        device_id=device.device_id,
        ip_address=getattr(admin, "request_ip", None),
        request_id=getattr(admin, "request_id", None),
        description=f"Device blocked by admin {admin.id}",
        metadata={"admin_id": admin.id, "reason": payload.reason, "sessions_revoked": revoked},
    )
    db.commit()
    return MessageResponse(message=f"Device blocked; {revoked} session(s) signed out")


@router.post("/devices/{device_pk}/unblock", response_model=MessageResponse, summary="Unblock a device")
def unblock_device(
    device_pk: int,
    db: Session = Depends(get_db),
    admin: User = Depends(_manage),
) -> MessageResponse:
    device = _get_device(db, device_pk)
    device.status = "ACTIVE"
    device.blocked_reason = None
    SecurityEventService.record(
        db,
        sec_events.DEVICE_ACCESS_CHANGED,
        risk="MEDIUM",
        user_id=device.user_id,
        device_id=device.device_id,
        ip_address=getattr(admin, "request_ip", None),
        request_id=getattr(admin, "request_id", None),
        description=f"Device unblocked by admin {admin.id}",
        metadata={"admin_id": admin.id},
    )
    db.commit()
    return MessageResponse(message="Device unblocked")


@router.get(
    "/active-sessions",
    response_model=ActiveSessionPage,
    summary="Users with a live mobile device session",
    description="One row per user who is currently signed in on a mobile device (the single-device rule).",
)
def list_active_sessions(
    db: Session = Depends(get_db),
    _: User = Depends(_read),
) -> ActiveSessionPage:
    now = datetime.now(UTC)
    rows = (
        db.query(RefreshToken, User)
        .join(User, User.id == RefreshToken.user_id)
        .filter(
            RefreshToken.is_revoked == False,  # noqa: E712
            RefreshToken.device_id.isnot(None),
            RefreshToken.expires_at > now,
            User.is_deleted == False,  # noqa: E712
        )
        .order_by(RefreshToken.last_used_at.desc())
        .limit(1000)
        .all()
    )
    codes = dict(
        db.query(User.id, User.registration_code)
        .filter(User.id.in_({u.id for _, u in rows} or {-1}))
        .all()
    )
    devices = {
        (d.user_id, d.device_id): d
        for d in db.query(DeviceRegistration)
        .filter(DeviceRegistration.user_id.in_({u.id for _, u in rows} or {-1}))
        .all()
    }
    items = []
    for token, user in rows:
        dev = devices.get((user.id, token.device_id))
        items.append(
            ActiveSessionOut(
                session_id=token.family_id,
                user_id=user.id,
                user_name=user.full_name,
                reg_code=codes.get(user.id),
                role=user.role.code if user.role else "",
                device_id=token.device_id,
                platform=dev.platform if dev else None,
                model=dev.model if dev else None,
                os_version=dev.os_version if dev else None,
                app_version=dev.app_version if dev else None,
                ip_address=token.ip_address,
                signed_in_at=token.created_at,
                last_used_at=token.last_used_at,
                expires_at=token.expires_at,
            )
        )
    return ActiveSessionPage(total=len(items), items=items)


@router.post(
    "/sessions/{session_id}/revoke",
    response_model=MessageResponse,
    summary="Revoke one session (lost phone / changed device)",
    description="Ends the session immediately; the user can then sign in again from a new device.",
)
def revoke_session(
    session_id: str,
    db: Session = Depends(get_db),
    admin: User = Depends(_manage),
) -> MessageResponse:
    tokens = db.query(RefreshToken).filter(RefreshToken.family_id == session_id).all()
    if not tokens:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    revoked = (
        db.query(RefreshToken)
        .filter(RefreshToken.family_id == session_id, RefreshToken.is_revoked == False)  # noqa: E712
        .update({"is_revoked": True})
    )
    SecurityEventService.record(
        db,
        sec_events.SESSION_REVOKED,
        risk="MEDIUM",
        user_id=tokens[0].user_id,
        device_id=tokens[0].device_id,
        ip_address=getattr(admin, "request_ip", None),
        request_id=getattr(admin, "request_id", None),
        description=f"Session revoked by admin {admin.id}",
        metadata={"admin_id": admin.id, "tokens_revoked": revoked},
    )
    db.commit()
    return MessageResponse(message="Session revoked; the user can sign in again")


@router.post(
    "/users/{user_id}/revoke-sessions",
    response_model=MessageResponse,
    summary="Sign a user out of every device",
)
def revoke_user_sessions(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(_manage),
) -> MessageResponse:
    if not db.query(User.id).filter(User.id == user_id, User.is_deleted == False).first():  # noqa: E712
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    revoked = (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user_id, RefreshToken.is_revoked == False)  # noqa: E712
        .update({"is_revoked": True})
    )
    SecurityEventService.record(
        db,
        sec_events.SESSION_REVOKED,
        risk="MEDIUM",
        user_id=user_id,
        ip_address=getattr(admin, "request_ip", None),
        request_id=getattr(admin, "request_id", None),
        description=f"All sessions revoked by admin {admin.id}",
        metadata={"admin_id": admin.id, "sessions_revoked": revoked},
    )
    db.commit()
    return MessageResponse(message=f"{revoked} session(s) revoked")


# ---------------------------------------------------------------------------------------------------
# Endpoints for the signed-in mobile app (any authenticated user)
# ---------------------------------------------------------------------------------------------------


def _own_device(db: Session, user: User) -> DeviceRegistration | None:
    device_id = getattr(user, "session_device_id", None)
    if not device_id:
        return None
    return (
        db.query(DeviceRegistration)
        .filter(
            DeviceRegistration.user_id == user.id,
            DeviceRegistration.device_id == device_id,
            DeviceRegistration.is_deleted == False,  # noqa: E712
        )
        .first()
    )


@router.post("/device-status", response_model=DevicePolicy, summary="Report device security posture")
def report_device_status(
    payload: DeviceStatusReport,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> DevicePolicy:
    """Store the posture the app observed and return what that posture means under the current policy."""
    device = _own_device(db, user)
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No device is registered for this session. Sign in again from the app.",
        )
    ip = getattr(user, "request_ip", None)
    rid = getattr(user, "request_id", None)

    def changed_to_true(old: bool, new: bool) -> bool:
        return new and not old

    findings = (
        (changed_to_true(device.developer_options, payload.developer_options), sec_events.DEVELOPER_OPTIONS,
         "MEDIUM", "Developer Options enabled on device"),
        (changed_to_true(device.is_rooted, payload.is_rooted), sec_events.ROOT_DETECTED,
         "HIGH", "Rooted device reported"),
        (changed_to_true(device.is_emulator, payload.is_emulator), sec_events.EMULATOR_DETECTED,
         "HIGH", "Emulator reported"),
        (changed_to_true(device.mock_location_enabled, payload.mock_location_enabled), sec_events.MOCK_LOCATION,
         "HIGH", "Mock location app/setting reported on device"),
    )
    for fire, event_type, risk, text in findings:
        if fire:
            SecurityEventService.record(
                db, event_type, risk=risk, user_id=user.id, device_id=device.device_id,
                ip_address=ip, request_id=rid, description=text,
            )
    if payload.usb_debugging and not device.developer_options:
        SecurityEventService.record(
            db, sec_events.USB_DEBUGGING, risk="MEDIUM", user_id=user.id, device_id=device.device_id,
            ip_address=ip, request_id=rid, description="USB debugging enabled on device",
        )
    if payload.debug_build and get_settings().ENVIRONMENT == "production" and not is_debug_build(device):
        SecurityEventService.record(
            db, sec_events.DEBUG_BUILD_IN_PRODUCTION, risk="HIGH", user_id=user.id,
            device_id=device.device_id, ip_address=ip, request_id=rid,
            description="A debuggable (developer) app build connected to the production server; "
            "device-posture exemptions are not applied",
        )

    device.developer_options = payload.developer_options
    device.is_rooted = payload.is_rooted
    device.is_emulator = payload.is_emulator
    device.debugger_attached = payload.debugger_attached
    device.mock_location_enabled = payload.mock_location_enabled
    version = (payload.app_version or (device.app_version or "")).removesuffix(DEBUG_BUILD_SUFFIX)
    if payload.debug_build:
        version = version[: 40 - len(DEBUG_BUILD_SUFFIX)] + DEBUG_BUILD_SUFFIX
    device.app_version = version or None
    device.os_version = payload.os_version or device.os_version
    device.security_reported_at = datetime.now(UTC)
    device.last_seen_at = datetime.now(UTC)
    device.last_ip = ip
    db.commit()
    return _policy_for(db, device, user)


@router.get("/policy", response_model=DevicePolicy, summary="Security policy applying to this device")
def get_policy(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> DevicePolicy:
    return _policy_for(db, _own_device(db, user), user)


def _policy_for(db: Session, device: DeviceRegistration | None, user: User) -> DevicePolicy:
    s = get_settings()
    verdict = evaluate_device_posture(db, device)
    return DevicePolicy(
        developer_options_policy=s.DEVELOPER_OPTIONS_POLICY,
        root_policy=s.ROOT_POLICY,
        emulator_policy=s.EMULATOR_POLICY,
        gps_enforcement_mode=s.GPS_ENFORCEMENT_MODE,
        gps_max_accuracy_m=s.GPS_MAX_ACCURACY_M,
        max_active_devices=1,
        device_blocked=bool(device and device.status == "BLOCKED"),
        submissions_allowed=not verdict.blocking,
        blocking_reasons=verdict.blocking,
        flagged_reasons=verdict.flagged,
        debug_overrides_allowed=debug_overrides_allowed(),
        mock_location_action=mock_location_action(db),
    )
