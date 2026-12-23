"""Authentication and permission FastAPI dependencies."""

from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, object_session

from app.core.client import get_client_ip
from app.core.security import decode_access_token
from app.db.session import get_db
from app.modules.auth.models import RefreshToken
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.users.models import User

security_bearer = HTTPBearer(auto_error=True)

_BEARER = {"WWW-Authenticate": "Bearer"}


def _deny(
    db: Session,
    request: Request,
    *,
    event_type: str,
    description: str,
    status_code: int,
    detail: str,
    user_id: int | None = None,
    device_id: str | None = None,
    risk: str = "MEDIUM",
    headers: dict[str, str] | None = None,
) -> HTTPException:
    """Record a security event for a rejected request and build the HTTP error (never leaks internals)."""
    try:
        SecurityEventService.record(
            db,
            event_type,
            risk=risk,
            user_id=user_id,
            device_id=device_id,
            ip_address=get_client_ip(request),
            request_id=getattr(request.state, "request_id", None),
            description=description,
            metadata={"path": request.url.path, "method": request.method},
            commit=True,
        )
    except Exception:  # monitoring failures must never change the response
        db.rollback()
    return HTTPException(status_code=status_code, detail=detail, headers=headers)


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Security(security_bearer),
    db: Session = Depends(get_db),
) -> User:
    """Validate the Bearer access token and return the current user.

    Beyond signature/expiry/issuer/audience, the token is bound to a *session* (``sid``): once the
    session's refresh-token family is revoked (logout, password change, reuse detection, admin
    revocation) the access token stops working immediately instead of living out its lifetime.
    """
    # Within ONE request the RBAC gate (core.rbac.enforce_role_policy, writes only) and the endpoint's own
    # Depends(get_current_user) both authenticate. Reuse the result of the first full check for the second,
    # but only for the same bearer token and the same database session; nothing is kept across requests.
    cached = getattr(request.state, "auth_current_user", None)
    if cached is not None:
        cached_user, cached_token, cached_db = cached
        if cached_token == credentials.credentials and cached_db is db and object_session(cached_user) is db:
            return cached_user

    try:
        payload = decode_access_token(credentials.credentials)
    except HTTPException:
        raise _deny(
            db,
            request,
            event_type=sec_events.TOKEN_INVALID,
            description="Rejected an invalid, expired or malformed access token",
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers=_BEARER,
        ) from None

    try:
        user_id = int(payload.get("sub") or 0)
    except (TypeError, ValueError):
        user_id = 0
    if user_id <= 0:
        raise _deny(
            db,
            request,
            event_type=sec_events.TOKEN_INVALID,
            description="Access token has no valid subject",
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers=_BEARER,
        )

    session_id = payload.get("sid")
    device_id = payload.get("did")
    if session_id:
        active = (
            db.query(RefreshToken.id)
            .filter(
                RefreshToken.family_id == session_id,
                RefreshToken.user_id == user_id,
                RefreshToken.is_revoked == False,  # noqa: E712
                RefreshToken.expires_at > datetime.now(UTC),
            )
            .first()
        )
        if not active:
            raise _deny(
                db,
                request,
                event_type=sec_events.TOKEN_INVALID,
                description="Access token belongs to a revoked or expired session",
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session is no longer active. Please sign in again.",
                user_id=user_id,
                device_id=device_id,
                headers=_BEARER,
            )

    user = db.query(User).filter(User.id == user_id, User.is_deleted == False).first()  # noqa: E712
    if not user:
        raise _deny(
            db,
            request,
            event_type=sec_events.TOKEN_INVALID,
            description="Token subject no longer exists",
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers=_BEARER,
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated. Contact administrator.",
        )

    if user.locked_until:
        locked = user.locked_until if user.locked_until.tzinfo else user.locked_until.replace(tzinfo=UTC)
        if locked > datetime.now(UTC):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is temporarily locked. Please try again later.",
            )

    # Request-scoped context used by services (device policy, GPS evidence, audit)
    user.session_id = session_id  # type: ignore[attr-defined]
    user.session_device_id = device_id  # type: ignore[attr-defined]
    user.request_ip = get_client_ip(request)  # type: ignore[attr-defined]
    user.request_id = getattr(request.state, "request_id", None)  # type: ignore[attr-defined]
    request.state.auth_current_user = (user, credentials.credentials, db)
    return user


def require_permission(permission_code: str) -> Callable[[User], User]:
    """Dependency factory checking that the current user's role has permission_code."""

    def _dependency(current_user: User = Depends(get_current_user)) -> User:
        # ADMIN and ERP ADMIN roles have superuser override on all permissions
        if current_user.role and current_user.role.code in ("ADMIN", "ERP ADMIN"):
            return current_user

        from app.core.rbac import effective_permissions

        user_permissions = (
            set(effective_permissions(current_user.role.code, {p.code for p in current_user.role.permissions}))
            if current_user.role
            else set()
        )
        if permission_code not in user_permissions:
            db = object_session(current_user)
            if db is not None:
                try:
                    SecurityEventService.record(
                        db,
                        sec_events.PERMISSION_DENIED,
                        risk="MEDIUM",
                        user_id=current_user.id,
                        device_id=getattr(current_user, "session_device_id", None),
                        ip_address=getattr(current_user, "request_ip", None),
                        request_id=getattr(current_user, "request_id", None),
                        description=f"Permission '{permission_code}' denied",
                        metadata={"permission": permission_code},
                        commit=True,
                    )
                except Exception:
                    db.rollback()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: missing required permission '{permission_code}'",
            )
        return current_user

    return _dependency
