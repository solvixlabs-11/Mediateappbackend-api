"""Authentication domain business logic and session security."""

import logging
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.rbac import effective_permissions
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from app.modules.auth.constants import (
    AUTH_LOGIN_FAILED,
    AUTH_LOGIN_SUCCESS,
    AUTH_LOGOUT,
    AUTH_LOGOUT_ALL,
    AUTH_PASSWORD_CHANGED,
    AUTH_REGISTER,
    AUTH_TOKEN_REFRESH,
    AUTH_TOKEN_REUSE_DETECTED,
)
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import (
    AuthConfigResponse,
    ChangePasswordRequest,
    DemoAccount,
    LoginRequest,
    RegisterRequest,
    SessionInfo,
    TokenResponse,
    UserSummary,
)
from app.modules.security import events as sec_events
from app.modules.security.devices import DeviceService
from app.modules.security.events import SecurityEventService
from app.modules.users.models import User

logger = logging.getLogger(__name__)
settings = get_settings()

# Verified against when the account does not exist, so unknown/known emails take similar time.
_DUMMY_HASH = hash_password("not-a-real-password-timing-equaliser")

REGISTRABLE_ROLE_CODES = frozenset({"ADMIN", "MANAGER", "MR"})
ADMIN_ROLE_CODES = frozenset({"ADMIN", "ERP ADMIN"})


def ensure_utc(dt: datetime) -> datetime:
    """Ensure datetime is timezone-aware in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def password_policy_problem(password: str, email: str | None = None) -> str | None:
    """Return a human-readable reason a new password is unacceptable, or None when it passes."""
    if len(password) < 8:
        return "Password must be at least 8 characters"
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        return "Password must contain both letters and numbers"
    lowered = password.lower()
    if email and (lowered == email.lower() or lowered == email.split("@")[0].lower()):
        return "Password must not be your email address"
    if lowered in {"password1", "password123", "12345678a", "qwerty123", "admin1234", "welcome123"}:
        return "Password is too common"
    return None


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
            role=role_code,
            force_password_change=user.force_password_change,
            permissions=perms,
        )

    def login(
        self,
        request: LoginRequest,
        ip_address: str | None = None,
        user_agent: str | None = None,
        request_id: str | None = None,
    ) -> TokenResponse:
        """Authenticate user credentials and issue tokens."""
        now = datetime.now(UTC)
        user = self.repo.get_user_by_email(request.email)

        device_info = request.device
        device_id = device_info.device_id if device_info else None

        def fail(user_id: int | None, event: str, risk: str, why: str) -> None:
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

        # Unknown user: spend comparable time hashing so response timing does not reveal existence
        if not user:
            verify_password(request.password, _DUMMY_HASH)
            fail(None, sec_events.LOGIN_FAILED, "LOW", "Login failed: unknown account")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        # Temporary lockout after repeated failures
        if user.locked_until and ensure_utc(user.locked_until) > now:
            fail(user.id, sec_events.LOGIN_LOCKED, "MEDIUM", "Login refused: account temporarily locked")
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed attempts. Try again later.",
            )

        # Password check (before revealing anything about the account state)
        if not verify_password(request.password, user.hashed_password):
            user.failed_login_attempts = (user.failed_login_attempts or 0) + 1
            locked = user.failed_login_attempts >= settings.LOGIN_MAX_FAILED_ATTEMPTS
            if locked:
                user.locked_until = now + timedelta(minutes=settings.LOGIN_LOCKOUT_MINUTES)
                user.failed_login_attempts = 0
            fail(
                user.id,
                sec_events.LOGIN_LOCKED if locked else sec_events.LOGIN_FAILED,
                "HIGH" if locked else "LOW",
                "Account locked after repeated failed logins" if locked else "Login failed: bad password",
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        # Deactivated or soft-deleted user (only disclosed to someone who knows the password)
        if not user.is_active or user.is_deleted:
            fail(user.id, sec_events.LOGIN_FAILED, "MEDIUM", "Login rejected: account deactivated")
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is deactivated. Contact your administrator.",
            )

        # Device registration, block list and active-device limit
        if device_info:
            devices = DeviceService(self.db)
            devices.register_for_login(user, device_info, ip_address=ip_address, request_id=request_id)
            devices.enforce_device_limit(
                user, device_info.device_id, ip_address=ip_address, request_id=request_id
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
        self.repo.save_refresh_token(
            user_id=user.id,
            token_hash=token_hash,
            family_id=family_id,
            expires_at=refresh_expire,
            device_id=device_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.repo.create_audit_log(
            action=AUTH_LOGIN_SUCCESS,
            user_id=user.id,
            details=f"Login successful for role {user_summary.role}",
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
            description=f"Login successful ({user_summary.role})",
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

        # Reuse detection (Architecture 6.3)
        if token_record.is_revoked:
            revoked_count = self.repo.revoke_token_family(token_record.family_id)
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
        new_token_record = self.repo.save_refresh_token(
            user_id=user.id,
            token_hash=new_token_hash,
            family_id=token_record.family_id,
            expires_at=new_refresh_expire,
            device_id=token_record.device_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        # Revoke the consumed token and link to successor
        self.repo.revoke_refresh_token(token_record, replaced_by_id=new_token_record.id)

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

    def change_password(
        self,
        user: User,
        request: ChangePasswordRequest,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> None:
        """Verify old password, update to new hashed password, and revoke sessions."""
        if not verify_password(request.old_password, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Current password does not match",
            )

        if request.old_password == request.new_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="New password must be different from current password",
            )

        problem = password_policy_problem(request.new_password, user.email)
        if problem:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=problem)

        user.hashed_password = hash_password(request.new_password)
        user.force_password_change = False
        self.repo.revoke_all_user_tokens(user.id)
        SecurityEventService.record(
            self.db,
            sec_events.PASSWORD_CHANGE,
            risk="MEDIUM",
            user_id=user.id,
            device_id=getattr(user, "session_device_id", None),
            ip_address=ip_address,
            request_id=getattr(user, "request_id", None),
            description="Password changed; all sessions revoked",
        )

        self.repo.create_audit_log(
            action=AUTH_PASSWORD_CHANGED,
            user_id=user.id,
            details="Password changed successfully; all existing sessions revoked",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.db.commit()

    def get_me(self, user: User) -> UserSummary:
        """Retrieve current authenticated user profile and permissions."""
        return self._build_user_summary(user)

    def register(
        self,
        request: RegisterRequest,
        actor: User,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> UserSummary:
        """Register a new user account on behalf of an already-authorized actor.

        The requested role is validated against an explicit allow-list and creating an
        ADMIN requires the actor to be an ADMIN; the client can never self-assign privilege.
        """
        requested_code = request.role_code.strip().upper()
        if requested_code not in REGISTRABLE_ROLE_CODES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid role requested",
            )
        actor_role = actor.role.code if actor.role else ""
        if requested_code == "ADMIN" and actor_role not in ADMIN_ROLE_CODES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators may create administrator accounts",
            )

        problem = password_policy_problem(request.password, request.email)
        if problem:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=problem)

        existing = self.repo.get_user_by_email(request.email)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An account with this email address already exists",
            )

        role = self.repo.get_role_by_code(requested_code)
        if not role:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid role requested",
            )

        new_user = User(
            email=request.email.strip().lower(),
            full_name=request.full_name.strip(),
            phone=request.phone.strip() if request.phone else None,
            hashed_password=hash_password(request.password),
            role_id=role.id,
            is_active=True,
            force_password_change=False,
        )
        self.repo.create_user(new_user)
        self.repo.create_audit_log(
            action=AUTH_REGISTER,
            user_id=new_user.id,
            details=f"User registered with role {role.code} by user {actor.id}",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        self.db.commit()
        return self._build_user_summary(new_user)

    def get_auth_config(self) -> AuthConfigResponse:
        """Return public auth configuration, available roles, and dev demo accounts."""
        active_roles = self.repo.get_active_roles()
        role_codes = [r.code for r in active_roles]

        demo_accounts: list[DemoAccount] = []
        if settings.ENVIRONMENT == "development":
            demo_accounts = [
                DemoAccount(
                    role="MR",
                    email="mr@mediatehealthcare.com",
                    password="Mr@123",
                    label="Medical Representative",
                    description="Field force visits, DCR reporting, and chemist orders",
                ),
                DemoAccount(
                    role="MANAGER",
                    email="manager@mediatehealthcare.com",
                    password="Manager@123",
                    label="Regional Manager",
                    description="Team supervision, visit tracking, and approvals",
                ),
                DemoAccount(
                    role="ADMIN",
                    email="admin@mediatehealthcare.com",
                    password="Admin@123",
                    label="System Administrator",
                    description="Full administrative access and system configuration",
                ),
            ]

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
            demo_accounts=demo_accounts,
        )
