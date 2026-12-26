"""Authentication domain business logic and session security."""

import hmac
import logging
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.validators import mobile_match_key, normalize_reg_code
from app.core.config import get_settings
from app.core.rbac import effective_permissions
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_token,
)
from app.modules.auth.constants import (
    AUTH_LOGIN_FAILED,
    AUTH_LOGIN_SUCCESS,
    AUTH_LOGOUT,
    AUTH_LOGOUT_ALL,
    AUTH_TOKEN_REFRESH,
    AUTH_TOKEN_REUSE_DETECTED,
)
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    AuthConfigResponse,
    DeviceInfo,
    LoginRequest,
    SessionInfo,
    TokenResponse,
    UserSummary,
)
from app.modules.security import events as sec_events
from app.modules.security.devices import ACTIVE_DEVICE_MESSAGE, DeviceService
from app.modules.security.events import SecurityEventService
from app.modules.users.models import User

logger = logging.getLogger(__name__)
settings = get_settings()

MR_ROLE_CODE = "MR"
INVALID_CREDENTIALS_DETAIL = "Invalid registration code or mobile number"
MOBILE_REQUIRED_DETAIL = "Medical Representatives can only sign in from the mobile app."


def ensure_utc(dt: datetime) -> datetime:
    """Ensure datetime is timezone-aware in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class AuthService:
    """Authentication and session management service implementing security policies."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AuthRepository(db)

    def _extract_permissions(self, user: User) -> list[str]:
        """Extract flat permission codes for a user, granting all if ADMIN."""
        if not user.role:
            return []
        if user.role.code == "ADMIN":
            from app.modules.users.models import Permission

            all_perms = self.db.query(Permission).all()
            return [p.code for p in all_perms]
        return effective_permissions(user.role.code, {p.code for p in user.role.permissions})

    def _build_user_summary(self, user: User) -> UserSummary:
        """Construct UserSummary with permissions."""
        role_code = user.role.code if user.role else "MR"
        perms = self._extract_permissions(user)
        return UserSummary(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            phone=user.phone,
            reg_code=user.employee_profile.reg_code if user.employee_profile else None,
            role=role_code,
            force_password_change=user.force_password_change,
            permissions=perms,
        )

    def _record_login_failure(
        self,
        user_id: int | None,
        event: str,
        risk: str,
        why: str,
        *,
        device_id: str | None,
        ip_address: str | None,
        user_agent: str | None,
        request_id: str | None,
    ) -> None:
        """Audit + security-event a refused sign-in. ``why`` must never contain credentials."""
        self.repo.create_audit_log(
            action=AUTH_LOGIN_FAILED,
            user_id=user_id,
            entity_id=None if user_id else "unknown",
            details=why,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        SecurityEventService.record(
            self.db,
            event,
            risk=risk,
            user_id=user_id,
            device_id=device_id,
            ip_address=ip_address,
            request_id=request_id,
            description=why,
        )
        self.db.commit()

    def _register_failed_attempt(self, user: User, now: datetime) -> bool:
        """Count a wrong credential against the account; True when this attempt locked it."""
        user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
        locked = user.failed_login_attempts >= settings.LOGIN_MAX_FAILED_ATTEMPTS
        if locked:
            user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
            user.failed_login_attempts = 0
        return locked

    def _complete_login(
        self,
        user: User,
        device_info: DeviceInfo | None,
        *,
        method: str,
        now: datetime,
        ip_address: str | None,
        user_agent: str | None,
        request_id: str | None,
    ) -> TokenResponse:
        """Shared tail of every sign-in method: device policy, session tokens, audit trail."""
        device_id = device_info.device_id if device_info else None

        # Device registration, block list and the single-active-device rule (mobile sessions only)
        if device_info:
            devices = DeviceService(self.db)
            devices.register_for_login(user, device_info, ip_address=ip_address, request_id=request_id)
            devices.reject_if_logged_in_elsewhere(
                user, device_info, ip_address=ip_address, request_id=request_id
            )

        # Authentication succeeded: reset counters and record last login
        self.repo.update_user_login_success(user)

        # Issue access token (bound to the session) and rotating refresh token
        user_summary = self._build_user_summary(user)
        raw_refresh, token_hash, family_id, refresh_expire = create_refresh_token()
        access_token, expire_at = create_access_token(
            subject=user.id,
            role=user_summary.role,
            permissions=user_summary.permissions,
            session_id=family_id,
            device_id=device_id,
        )
        try:
            self.repo.save_refresh_token(
                user_id=user.id,
                token_hash=token_hash,
                family_id=family_id,
                expires_at=refresh_expire,
                device_id=device_id,
                ip_address=ip_address,
                user_agent=user_agent,
            )
        except IntegrityError:
            # Lost a race with a concurrent login: the unique "one active mobile session" index held.
            self.db.rollback()
            if device_info:
                SecurityEventService.record(
                    self.db,
                    sec_events.LOGIN_BLOCKED_ACTIVE_DEVICE,
                    risk="HIGH",
                    user_id=user.id,
                    device_id=device_id,
                    ip_address=ip_address,
                    request_id=request_id,
                    description="Login refused: concurrent login already holds the device session",
                )
                self.db.commit()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ACTIVE_DEVICE_MESSAGE) from None

        self.repo.create_audit_log(
            action=AUTH_LOGIN_SUCCESS,
            user_id=user.id,
            details=f"Login successful for role {user_summary.role} ({method})",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        SecurityEventService.record(
            self.db,
            sec_events.LOGIN_SUCCESS,
            risk="LOW",
            user_id=user.id,
            device_id=device_id,
            ip_address=ip_address,
            request_id=request_id,
            description=f"Login successful ({user_summary.role}, {method})",
        )
        self.db.commit()

        expires_in = int((expire_at - now).total_seconds())
        return TokenResponse(
            access_token=access_token,
            refresh_token=raw_refresh,
            token_type="Bearer",
            expires_in=expires_in,
            user=user_summary,
        )

    def login(
        self,
        request: LoginRequest,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> TokenResponse:
        """Authenticate ANY user (Admin, Manager, MR) with Registration Code + registered mobile number.

        Every refusal before the pair is proven correct returns the same 401, so a caller cannot learn
        whether a code exists. Wrong mobiles count towards the account's lockout like wrong passwords.
        Neither the code nor the mobile number is written to logs, audit rows or security events.
        """
        now = datetime.now(UTC)
        device_info = request.device
        device_id = device_info.device_id if device_info else None

        def fail(user_id: int | None, event: str, risk: str, why: str) -> None:
            self._record_login_failure(
                user_id,
                event,
                risk,
                why,
                device_id=device_id,
                ip_address=ip_address,
                user_agent=user_agent,
                request_id=request_id,
            )

        def invalid() -> HTTPException:
            return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=INVALID_CREDENTIALS_DETAIL)

        try:
            reg_code = normalize_reg_code(request.reg_code)
        except ValueError:
            reg_code = None
        mobile_key = mobile_match_key(request.mobile)
        if not reg_code or not mobile_key:
            fail(None, sec_events.LOGIN_FAILED, "LOW", "Login failed: malformed code or mobile")
            raise invalid()

        matches = self.repo.get_users_by_reg_code(reg_code)
        if not matches:
            fail(None, sec_events.LOGIN_FAILED, "LOW", "Login failed: unknown registration code")
            raise invalid()
        if len(matches) > 1:
            fail(None, sec_events.LOGIN_FAILED, "HIGH", "Login refused: registration code mapped to several users")
            raise invalid()
        user = matches[0]

        if user.locked_until and ensure_utc(user.locked_until) > now:
            fail(user.id, sec_events.LOGIN_LOCKED, "MEDIUM", "Login refused: account temporarily locked")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed attempts. Try again later.",
            )

        stored_key = mobile_match_key(user.phone)
        if not stored_key or not hmac.compare_digest(stored_key, mobile_key):
            locked = self._register_failed_attempt(user, now)
            fail(
                user.id,
                sec_events.LOGIN_LOCKED if locked else sec_events.LOGIN_FAILED,
                "HIGH" if locked else "LOW",
                "Account locked after repeated failed logins" if locked else "Login failed: mobile mismatch",
            )
            raise invalid()

        # From here the caller has proven the pair, so specific reasons may be disclosed.
        if not user.is_active or user.is_deleted:
            fail(user.id, sec_events.LOGIN_FAILED, "MEDIUM", "Login rejected: account deactivated")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is deactivated. Contact your administrator.",
            )
        if not user.role:
            fail(user.id, sec_events.LOGIN_FAILED, "MEDIUM", "Login rejected: account has no role")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your account has no role assigned. Contact your administrator.",
            )
        if user.role.code == MR_ROLE_CODE and device_info is None:
            fail(user.id, sec_events.LOGIN_FAILED, "MEDIUM", "Login rejected: no mobile device identity")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=MOBILE_REQUIRED_DETAIL)
        profile = user.employee_profile
        if profile is None or not profile.login_enabled:
            fail(user.id, sec_events.LOGIN_FAILED, "MEDIUM", "Login rejected: sign-in disabled by admin")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Sign-in is disabled for this account. Contact your administrator.",
            )
        if self.repo.other_users_with_mobile(user.id, mobile_key):
            fail(user.id, sec_events.LOGIN_FAILED, "HIGH", "Login refused: mobile number shared by another user")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Your login mapping needs review. Contact your administrator.",
            )

        return self._complete_login(
            user,
            device_info,
            method="reg_code",
            now=now,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )

    def refresh(
        self,
        refresh_token_raw: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> TokenResponse:
        """Rotate refresh token: revoke existing, issue new pair, detect reuse."""
        now = datetime.now(UTC)
        token_hash = hash_token(refresh_token_raw)
        token_record = self.repo.get_refresh_token_by_hash(token_hash)

        if not token_record:
            self.repo.create_audit_log(
                action=AUTH_TOKEN_REFRESH,
                details="Refresh failed: token not found",
                ip_address=ip_address,
                user_agent=user_agent,
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid refresh token",
            )

        # Reuse detection (Architecture 6.3). An old token used while its session is still open means that two
        # parties hold it: end the session and alert. If there was nothing left to end, the session was already
        # over (logout, force logout, a new sign-in on the phone) and an app only tried its saved login once more.
        if token_record.is_revoked:
            revoked_count = self.repo.revoke_token_family(token_record.family_id)
            if not revoked_count:
                SecurityEventService.record(
                    self.db,
                    sec_events.TOKEN_INVALID,
                    risk="LOW",
                    user_id=token_record.user_id,
                    device_id=token_record.device_id,
                    ip_address=ip_address,
                    request_id=request_id,
                    description="Refresh refused: the session had already ended",
                )
                self.db.commit()
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Your session has ended. Please log in again.",
                )
            self.repo.create_audit_log(
                action=AUTH_TOKEN_REUSE_DETECTED,
                user_id=token_record.user_id,
                details=(
                    f"Token reuse detected! Revoked {revoked_count} "
                    f"tokens in family {token_record.family_id}"
                ),
                ip_address=ip_address,
                user_agent=user_agent,
            )
            SecurityEventService.record(
                self.db,
                sec_events.TOKEN_REUSE,
                risk="CRITICAL",
                user_id=token_record.user_id,
                device_id=token_record.device_id,
                ip_address=ip_address,
                request_id=request_id,
                description="Refresh token reuse detected; session revoked",
                metadata={"revoked_tokens": revoked_count},
            )
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=(
                    "Security alert: Token reuse detected. All active sessions have been revoked."
                ),
            )

        # Expiry check
        if ensure_utc(token_record.expires_at) < now:
            self.repo.revoke_refresh_token(token_record)
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh token has expired. Please log in again.",
            )

        # Check that user is still active and valid
        user = token_record.user
        if not user or not user.is_active or user.is_deleted:
            self.repo.revoke_refresh_token(token_record)
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is deactivated.",
            )

        # Issue new rotated refresh token in the SAME family
        new_raw_refresh, new_token_hash, _, new_refresh_expire = create_refresh_token(
            family_id=token_record.family_id
        )
        # Retire the consumed token FIRST: the one-active-mobile-session index allows only one live token
        self.repo.revoke_refresh_token(token_record)
        new_token_record = self.repo.save_refresh_token(
            user_id=user.id,
            token_hash=new_token_hash,
            family_id=token_record.family_id,
            expires_at=new_refresh_expire,
            device_id=token_record.device_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        # Link the consumed token to its successor
        token_record.replaced_by_token_id = new_token_record.id

        user_summary = self._build_user_summary(user)
        access_token, expire_at = create_access_token(
            subject=user.id,
            role=user_summary.role,
            permissions=user_summary.permissions,
            session_id=token_record.family_id,
            device_id=token_record.device_id,
        )

        self.repo.create_audit_log(
            action=AUTH_TOKEN_REFRESH,
            user_id=user.id,
            details=f"Token rotated successfully in family {token_record.family_id}",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.db.commit()

        expires_in = int((expire_at - now).total_seconds())
        return TokenResponse(
            access_token=access_token,
            refresh_token=new_raw_refresh,
            token_type="Bearer",
            expires_in=expires_in,
            user=user_summary,
        )

    def logout(
        self,
        user: User,
        refresh_token_raw: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """Revoke the whole current session (refresh family) and log audit event."""
        family_ids: set[str] = set()
        sid = getattr(user, "session_id", None)
        if sid:
            family_ids.add(sid)
        if refresh_token_raw:
            token_hash = hash_token(refresh_token_raw)
            token_record = self.repo.get_refresh_token_by_hash(token_hash)
            if token_record and token_record.user_id == user.id:
                self.repo.revoke_refresh_token(token_record)
                family_ids.add(token_record.family_id)
        for family_id in family_ids:
            self.repo.revoke_session(user.id, family_id)

        self.repo.create_audit_log(
            action=AUTH_LOGOUT,
            user_id=user.id,
            details="User logged out",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        SecurityEventService.record(
            self.db,
            sec_events.LOGOUT,
            risk="LOW",
            user_id=user.id,
            device_id=getattr(user, "session_device_id", None),
            ip_address=ip_address,
            request_id=getattr(user, "request_id", None),
            description="User logged out",
        )
        self.db.commit()

    def list_sessions(self, user: User) -> list[SessionInfo]:
        """Active sessions (devices) of the user; the caller's own session is flagged."""
        current = getattr(user, "session_id", None)
        return [
            SessionInfo(
                session_id=t.family_id,
                device_id=t.device_id,
                ip_address=t.ip_address,
                user_agent=t.user_agent,
                created_at=t.created_at,
                last_used_at=t.last_used_at,
                expires_at=t.expires_at,
                current=bool(current and t.family_id == current),
            )
            for t in self.repo.list_active_sessions(user.id)
        ]

    def revoke_session(
        self,
        user: User,
        session_id: str,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """Sign one of the user's own sessions out (404 when it is not theirs, never leaking others')."""
        count = self.repo.revoke_session(user.id, session_id)
        if not count:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
        self.repo.create_audit_log(
            action=AUTH_LOGOUT,
            user_id=user.id,
            details="Session revoked by user",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        SecurityEventService.record(
            self.db,
            sec_events.SESSION_REVOKED,
            risk="LOW",
            user_id=user.id,
            ip_address=ip_address,
            request_id=getattr(user, "request_id", None),
            description="User revoked one of their sessions",
        )
        self.db.commit()

    def logout_all(
        self,
        user: User,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> int:
        """Revoke all active refresh tokens for the user across all devices."""
        count = self.repo.revoke_all_user_tokens(user.id)
        self.repo.create_audit_log(
            action=AUTH_LOGOUT_ALL,
            user_id=user.id,
            details=f"User logged out of all devices (revoked {count} tokens)",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.db.commit()
        return count

    def get_me(self, user: User) -> UserSummary:
        """Retrieve current authenticated user profile and permissions."""
        return self._build_user_summary(user)

    def get_auth_config(self) -> AuthConfigResponse:
        """Return public auth configuration, available roles, and dev demo accounts."""
        active_roles = self.repo.get_active_roles()
        role_codes = [r.code for r in active_roles]

        from app.modules.company_profile.models import CompanyProfile

        company = self.db.query(CompanyProfile).first()
        company_name = company.company_name if company else settings.PROJECT_NAME
        company_code = company.company_code if company else "MED"
        logo_url = (
            f"/api/v1/files/{company.logo_file_id}/download"
            if company and company.logo_file_id
            else None
        )

        return AuthConfigResponse(
            project_name=settings.PROJECT_NAME,
            version=settings.VERSION,
            environment=settings.ENVIRONMENT,
            roles=role_codes,
            company_name=company_name,
            company_code=company_code,
            logo_url=logo_url,
        )
