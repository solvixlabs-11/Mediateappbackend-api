"""Authentication endpoints and session management router."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.client import get_client_ip
from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.auth.schemas import (
    AuthConfigResponse,
    LoginRequest,
    LogoutRequest,
    MessageResponse,
    RefreshTokenRequest,
    SessionInfo,
    TokenResponse,
    UserSummary,
)
from app.modules.auth.service import AuthService
from app.modules.users.models import User

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _get_client_ip(request: Request) -> str | None:
    """Client IP; X-Forwarded-For is honoured only from configured trusted proxies."""
    return get_client_ip(request)


def _get_user_agent(request: Request) -> str | None:
    """Extract User-Agent string from request headers."""
    return request.headers.get("user-agent")


@router.get(
    "/config",
    response_model=AuthConfigResponse,
    summary="Get authentication metadata and configuration",
    description=(
        "Returns dynamic system metadata, active roles, and dev demo accounts if in dev mode."
    ),
)
def get_auth_config(
    db: Session = Depends(get_db),
) -> AuthConfigResponse:
    service = AuthService(db)
    return service.get_auth_config()


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Sign in with Registration Code and registered mobile number (all roles)",
    description=(
        "The only sign-in method for Admin, Manager and MR. Verifies the Registration Code (e.g. MED01) "
        "and registered mobile number, enforces one active mobile device per user, then issues a "
        "short-lived JWT access token and a rotating refresh token."
    ),
)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    return AuthService(db).login(
        request=payload,
        ip_address=_get_client_ip(request),
        user_agent=_get_user_agent(request),
        request_id=getattr(request.state, "request_id", None),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Rotate refresh token for new access/refresh pair",
    description=(
        "Rotates the refresh token. If an already revoked token is submitted, "
        "invalidates the whole session family."
    ),
)
def refresh(
    payload: RefreshTokenRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> TokenResponse:
    service = AuthService(db)
    return service.refresh(
        refresh_token_raw=payload.refresh_token,
        ip_address=_get_client_ip(request),
        user_agent=_get_user_agent(request),
        request_id=getattr(request.state, "request_id", None),
    )


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Logout current session",
    description="Revokes the specified refresh token and closes the session.",
)
def logout(
    request: Request,
    payload: LogoutRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    service = AuthService(db)
    raw_token = payload.refresh_token if payload else None
    service.logout(
        user=current_user,
        refresh_token_raw=raw_token,
        ip_address=_get_client_ip(request),
        user_agent=_get_user_agent(request),
    )
    return MessageResponse(message="Successfully logged out")


@router.post(
    "/logout-all",
    response_model=MessageResponse,
    summary="Logout from all devices",
    description="Revokes all active refresh tokens for the authenticated user.",
)
def logout_all(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    service = AuthService(db)
    count = service.logout_all(
        user=current_user,
        ip_address=_get_client_ip(request),
        user_agent=_get_user_agent(request),
    )
    return MessageResponse(message=f"Logged out from all devices ({count} session(s) revoked)")


@router.get(
    "/sessions",
    response_model=list[SessionInfo],
    summary="List my active sessions",
    description="Active login sessions (devices) of the authenticated user; the current one is flagged.",
)
def list_sessions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SessionInfo]:
    return AuthService(db).list_sessions(current_user)


@router.delete(
    "/sessions/{session_id}",
    response_model=MessageResponse,
    summary="Sign out one of my sessions",
    description="Revokes a single session (device) belonging to the authenticated user.",
)
def revoke_session(
    session_id: str,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    AuthService(db).revoke_session(
        current_user,
        session_id,
        ip_address=_get_client_ip(request),
        user_agent=_get_user_agent(request),
    )
    return MessageResponse(message="Session revoked")


@router.get(
    "/me",
    response_model=UserSummary,
    summary="Get current user profile and permissions",
    description="Returns authenticated user details along with permitted actions.",
)
def get_me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserSummary:
    service = AuthService(db)
    return service.get_me(current_user)
