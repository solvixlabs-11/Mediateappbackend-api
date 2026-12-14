"""User management and team hierarchy business service."""

import math
import re
import secrets
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.common.validators import (
    REG_CODE_PREFIX,
    mobile_match_key,
    normalize_reg_code,
    reg_code_number,
)
from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.scope import ScopeContext, UserRole, get_accessible_user_ids
from app.core.security import hash_password
from app.core.visibility import active_team_mr_ids
from app.modules.common.models import AuditLog
from app.modules.users.models import EmployeeProfile, Role, User
from app.modules.users.repository import UserRepository
from app.modules.users.schemas import (
    AssignManagerRequest,
    LiveTrackingCoordinates,
    LiveTrackingItem,
    LoginMappingIssue,
    ManagerMRAssignmentResponse,
    ManagerSummary,
    NextRegCodeResponse,
    ProfileUpdateRequest,
    RoleCreate,
    RoleResponse,
    RoleUpdate,
    UserCreate,
    UserListResponse,
    UserResponse,
    UserStatusUpdate,
    UserUpdate,
)

logger = get_logger(__name__)


class UserService:
    """Business logic for user administration, team hierarchy, and profile."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = UserRepository(db)
        self.settings = get_settings()

    # ---- MR login mapping (Registration Code + mobile) -------------------------------------------

    def next_reg_code(self) -> NextRegCodeResponse:
        """Next code in the MED sequence: one above the highest canonical code ever issued (MED01 first)."""
        highest = 0
        for (code,) in self.db.query(User.registration_code).filter(User.registration_code.isnot(None)):
            try:
                canonical = normalize_reg_code(code)
            except ValueError:
                continue
            if canonical:
                highest = max(highest, reg_code_number(canonical))
        return NextRegCodeResponse(reg_code=f"{REG_CODE_PREFIX}{highest + 1:02d}")

    def _ensure_reg_code_free(self, reg_code: str, user_id: int | None) -> None:
        clash = (
            self.db.query(User)
            .filter(User.registration_code == reg_code, User.id != (user_id or -1))
            .first()
        )
        if clash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Registration code {reg_code} is already assigned to another employee",
            )

    def _ensure_mobile_free(self, phone: str | None, user_id: int | None) -> None:
        """A registered mobile is a sign-in credential, so no other active employee may share it."""
        key = mobile_match_key(phone)
        if not key:
            return
        others = (
            self.db.query(User.id, User.phone)
            .filter(
                User.id != (user_id or -1),
                User.is_deleted == False,  # noqa: E712
                User.is_active == True,  # noqa: E712
                User.phone.like(f"%{key}"),
            )
            .all()
        )
        if any(mobile_match_key(p) == key for _, p in others):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This mobile number is already registered to another active employee",
            )

    def list_login_mapping_issues(self) -> list[LoginMappingIssue]:
        """Every Registration Code / mobile problem that blocks or endangers sign-in, all roles (Admin review)."""
        users = (
            self.db.query(User)
            .filter(User.is_deleted == False)  # noqa: E712
            .order_by(User.id)
            .all()
        )
        issues: list[LoginMappingIssue] = []
        by_code: dict[str, list[User]] = defaultdict(list)
        by_mobile: dict[str, list[User]] = defaultdict(list)

        def add(user: User, issue: str, detail: str) -> None:
            ep = user.employee_profile
            issues.append(
                LoginMappingIssue(
                    user_id=user.id,
                    full_name=user.full_name,
                    reg_code=ep.reg_code if ep else None,
                    role=user.role.code if user.role else "",
                    is_active=user.is_active,
                    login_enabled=ep.login_enabled if ep else False,
                    issue=issue,  # type: ignore[arg-type]
                    detail=detail,
                )
            )

        for user in users:
            if not user.is_active:
                continue  # inactive accounts cannot sign in whatever their mapping says
            raw_code = user.employee_profile.reg_code if user.employee_profile else None
            if raw_code:
                try:
                    canonical = normalize_reg_code(raw_code)
                except ValueError:
                    canonical = None
                    add(user, "INVALID_REG_CODE", "Registration code is not in the MED01 format")
                if canonical:
                    by_code[canonical].append(user)
            else:
                add(user, "MISSING_REG_CODE", "No registration code: this user cannot sign in")

            key = mobile_match_key(user.phone)
            if not user.phone:
                add(user, "MISSING_MOBILE", "No registered mobile number: this user cannot sign in")
            elif not key:
                add(user, "INVALID_MOBILE", "Registered mobile number is not a valid 10-digit number")
            else:
                by_mobile[key].append(user)

        for code, holders in by_code.items():
            if len(holders) > 1:
                for user in holders:
                    add(user, "DUPLICATE_REG_CODE", f"{code} is shared by {len(holders)} employees")
        for holders in by_mobile.values():
            if len(holders) > 1:
                for user in holders:
                    add(user, "DUPLICATE_MOBILE", f"Mobile number is shared by {len(holders)} active employees")
        return issues

    def get_user_scope_context(self, current_user: User) -> ScopeContext:
        """Build ScopeContext with team member IDs for managers."""
        role_code = current_user.role.code.upper() if current_user.role else "MR"
        if role_code in ("ADMIN", "ERP ADMIN", "SUPERADMIN"):
            role_enum = UserRole.ADMIN
        else:
            try:
                role_enum = UserRole(role_code)
            except ValueError:
                role_enum = UserRole.MR

        team_member_ids: list[int] = []
        if role_enum == UserRole.MANAGER:
            # same "open link" rule as every other gate (is_active, not deleted, unassigned_at empty)
            team_member_ids = active_team_mr_ids(self.db, current_user.id)

        return ScopeContext(
            user_id=current_user.id,
            role=role_enum,
            team_member_ids=team_member_ids,
        )

    def list_users(
        self,
        current_user: User,
        role_code: str | None = None,
        search: str | None = None,
        is_active: bool | None = None,
        resigned: bool | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> UserListResponse:
        """List users respecting data scoping rules."""
        context = self.get_user_scope_context(current_user)
        accessible_ids = get_accessible_user_ids(context)

        skip = (page - 1) * page_size
        total = self.repo.count_users(
            accessible_user_ids=accessible_ids,
            role_code=role_code,
            search=search,
            is_active=is_active,
            resigned=resigned,
        )
        users = self.repo.list_users(
            accessible_user_ids=accessible_ids,
            role_code=role_code,
            search=search,
            is_active=is_active,
            resigned=resigned,
            skip=skip,
            limit=page_size,
        )

        managers = self.repo.get_active_managers_by_mr([u.id for u in users])
        mapped = self._mapping_info([u.id for u in users])
        items = [self.to_user_response(u, managers, mapped) for u in users]
        total_pages = math.ceil(total / page_size) if total > 0 else 1

        return UserListResponse(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    def get_user_by_id(self, user_id: int, current_user: User) -> UserResponse:
        """Fetch user by ID with scope validation."""
        context = self.get_user_scope_context(current_user)
        accessible_ids = get_accessible_user_ids(context)

        if accessible_ids is not None and user_id not in accessible_ids:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied: User is not within your accessible team scope",
            )

        user = self.repo.get_by_id(user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {user_id} not found",
            )
        return self.to_user_response(user)

    def create_user(self, payload: UserCreate, current_user: User) -> UserResponse:
        """Create new user account (Admin only)."""
        import re
        from datetime import datetime

        # Every account signs in with Registration Code + mobile: both must be unique
        reg_code = payload.reg_code or self.next_reg_code().reg_code
        self._ensure_reg_code_free(reg_code, None)
        self._ensure_mobile_free(payload.phone, None)

        user_email = payload.email
        if not user_email:
            clean_reg = re.sub(r"[^a-zA-Z0-9]", "", reg_code or "").lower()
            clean_phone = re.sub(r"[^0-9]", "", payload.phone or "")
            clean_name = re.sub(r"[^a-zA-Z0-9]", "", payload.full_name or "").lower()
            suffix = clean_reg or clean_phone or clean_name or f"emp{int(datetime.now().timestamp())}"
            user_email = f"{suffix}@mediate.com"

        existing = self.repo.get_by_email(user_email)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A user with email '{user_email}' already exists",
            )

        role = self.repo.get_role_by_code(payload.role_code)
        if not role:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid role code '{payload.role_code}'. Valid roles: ADMIN, MANAGER, MR",
            )

        # Validate manager if provided
        if payload.manager_id:
            manager = self.repo.get_by_id(payload.manager_id)
            is_valid_mgr = (
                manager is not None
                and manager.is_active
                and manager.role.code in ("MANAGER", "ADMIN")
            )
            if not is_valid_mgr:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Manager ID {payload.manager_id} is invalid or not an active manager",
                )

        # There is no password sign-in: the stored hash is random and unusable (the column is kept
        # for rollback; see docs).
        hashed_pw = hash_password(secrets.token_urlsafe(32))
        new_user = self.repo.create_user(
            email=user_email,
            full_name=payload.full_name,
            phone=payload.phone,
            role_id=role.id,
            hashed_password=hashed_pw,
            force_password_change=False,
            created_by_user_id=current_user.id,
        )
        new_user.registration_code = reg_code
        self.db.flush()

        # Create detailed EmployeeProfile
        profile = EmployeeProfile(
            user_id=new_user.id,
            login_enabled=payload.login_enabled,
            dob=payload.dob,
            doj=payload.doj,
            delay_days=payload.delay_days or 0,
            alt_phone=payload.alt_phone,
            aadhar_no=payload.aadhar_no,
            pan_no=payload.pan_no,
            driving_license=payload.driving_license,
            uan_no=payload.uan_no,
            esic_no=payload.esic_no,
            contact_person_name=payload.contact_person_name,
            address_line1=payload.address_line1,
            address_line2=payload.address_line2,
            address_line3=payload.address_line3,
            area_name=payload.area_name,
            pincode=payload.pincode,
            city=payload.city,
            district=payload.district,
            state_code=payload.state_code,
            state=payload.state,
            latitude=payload.latitude,
            longitude=payload.longitude,
            bank_account_no=payload.bank_account_no,
            bank_beneficiary_name=payload.bank_beneficiary_name,
            bank_branch=payload.bank_branch,
            hq_allowance=payload.hq_allowance or 0.0,
            ex_allowance=payload.ex_allowance or 0.0,
            os_allowance=payload.os_allowance or 0.0,
            salary=payload.salary or 0.0,
            mobile_exp=payload.mobile_exp or 0.0,
            internet_exp=payload.internet_exp or 0.0,
            per_km_rate=payload.per_km_rate or 0.0,
            minimum_km=payload.minimum_km or 0.0,
        )
        self.db.add(profile)

        # If MR and manager specified, create initial assignment
        if role.code == "MR" and payload.manager_id:
            self.repo.create_assignment(
                manager_id=payload.manager_id,
                mr_id=new_user.id,
                assigned_by_user_id=current_user.id,
            )

        # Audit log
        self._log_audit(
            current_user.id,
            "USER_CREATED",
            "users",
            new_user.id,
            {"email": new_user.email, "role": role.code},
        )
        self.db.commit()
        self.db.refresh(new_user)

        return self.to_user_response(new_user)

    def update_user(self, user_id: int, payload: UserUpdate, current_user: User) -> UserResponse:
        """Update existing user record."""
        user = self.repo.get_by_id(user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {user_id} not found",
            )

        changes: dict[str, str | None] = {}
        old_code = user.employee_profile.reg_code if user.employee_profile else None
        old_mobile = mobile_match_key(user.phone)
        old_login_enabled = user.employee_profile.login_enabled if user.employee_profile else True
        if payload.reg_code is not None and payload.reg_code != old_code:
            self._ensure_reg_code_free(payload.reg_code, user.id)
        if payload.phone is not None:
            self._ensure_mobile_free(payload.phone, user.id)

        if payload.full_name is not None and payload.full_name.strip() != user.full_name:
            user.full_name = payload.full_name.strip()
            changes["full_name"] = user.full_name

        if payload.phone is not None and payload.phone.strip() != (user.phone or ""):
            user.phone = payload.phone.strip() if payload.phone else None
            changes["phone"] = "CHANGED"  # a sign-in credential for MRs: never copied into the audit trail

        if payload.email is not None:
            new_email = str(payload.email).strip().lower()
            if new_email != (user.email or "").lower():
                clash = self.repo.get_by_email(new_email)
                if clash and clash.id != user.id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"A user with email '{new_email}' already exists",
                    )
                user.email = new_email
                changes["email"] = new_email

        if payload.role_code is not None:
            new_role = self.repo.get_role_by_code(payload.role_code)
            if not new_role:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid role code '{payload.role_code}'",
                )
            if new_role.id != user.role_id:
                user.role_id = new_role.id
                changes["role_code"] = new_role.code

        # Reporting manager (MRs only): re-assign with history, like POST /users/{id}/assign-manager.
        if payload.manager_id is not None and user.role and user.role.code == "MR":
            active = self.repo.get_active_assignment_for_mr(user.id)
            if not active or active.manager_id != payload.manager_id:
                manager = self.repo.get_by_id(payload.manager_id)
                if not manager or not manager.is_active or manager.role.code not in ("MANAGER", "ADMIN"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Manager ID {payload.manager_id} is invalid or not an active manager",
                    )
                self.repo.close_active_assignment(user.id, updated_by_user_id=current_user.id)
                self.repo.create_assignment(
                    manager_id=manager.id, mr_id=user.id, assigned_by_user_id=current_user.id
                )
                changes["manager_id"] = str(manager.id)

        if payload.profile_picture_file_id is not None:
            user.profile_picture_file_id = payload.profile_picture_file_id
            changes["profile_picture_file_id"] = str(payload.profile_picture_file_id)

        # Update or create EmployeeProfile
        profile = user.employee_profile
        if not profile:
            profile = EmployeeProfile(user_id=user.id)
            self.db.add(profile)

        profile_fields = [
            "dob", "doj", "delay_days", "alt_phone", "aadhar_no", "pan_no", "driving_license",
            "uan_no", "esic_no", "contact_person_name", "address_line1", "address_line2", "address_line3",
            "area_name", "pincode", "city", "district", "state_code", "state", "latitude", "longitude",
            "bank_account_no", "bank_beneficiary_name", "bank_branch", "hq_allowance", "ex_allowance",
            "os_allowance", "salary", "mobile_exp", "internet_exp", "per_km_rate", "minimum_km",
            "login_enabled",
        ]
        if payload.reg_code is not None:
            user.registration_code = payload.reg_code
            changes["reg_code"] = str(payload.reg_code)
        for field in profile_fields:
            val = getattr(payload, field, None)
            if val is not None:
                setattr(profile, field, val)
                changes[field] = str(val)

        user.updated_by = current_user.id
        self.db.flush()

        # A changed sign-in mapping (or disabled sign-in) ends the user's existing sessions.
        if (
            profile.reg_code != old_code
            or mobile_match_key(user.phone) != old_mobile
            or (old_login_enabled and not profile.login_enabled)
        ):
            revoked = self.repo.revoke_all_user_tokens(user.id)
            changes["sessions_revoked"] = str(revoked)

        if changes:
            self._log_audit(
                current_user.id,
                "USER_UPDATED",
                "users",
                user.id,
                changes,
            )
            self.db.commit()
            self.db.refresh(user)

        return self.to_user_response(user)

    def update_status(
        self,
        user_id: int,
        payload: UserStatusUpdate,
        current_user: User,
    ) -> UserResponse:
        """Activate or deactivate user account with immediate token revocation (BR-14)."""
        user = self.repo.get_by_id(user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {user_id} not found",
            )

        if user.id == current_user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot deactivate your own account",
            )

        if not payload.is_active:
            # D3: customers must be reassigned or closed by Admin first, otherwise they would be left without an owner
            from app.modules.customers.assignments import active_assignment_count

            held = active_assignment_count(self.db, user.id)
            if held:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot deactivate: {held} customer assignment(s) are still active. "
                    "Reassign or close them first.",
                )

        user.is_active = payload.is_active
        user.updated_by = current_user.id

        revoked_count = 0
        if not payload.is_active:
            # BR-14: Deactivated users lose access immediately (tokens revoked)
            revoked_count = self.repo.revoke_all_user_tokens(user.id)
            logger.info(
                "Deactivated user %s (id: %s) and revoked %s active refresh tokens",
                user.email,
                user.id,
                revoked_count,
            )

        self._log_audit(
            current_user.id,
            "USER_STATUS_CHANGED",
            "users",
            user.id,
            {
                "is_active": str(payload.is_active),
                "reason": payload.reason or "",
                "revoked_tokens": str(revoked_count),
            },
        )
        self.db.commit()
        self.db.refresh(user)

        return self.to_user_response(user)

    def assign_manager(
        self,
        mr_id: int,
        payload: AssignManagerRequest,
        current_user: User,
    ) -> ManagerMRAssignmentResponse:
        """Assign or reassign an MR to a manager with full history tracking."""
        mr = self.repo.get_by_id(mr_id)
        if not mr or mr.role.code != "MR":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User ID {mr_id} is not an MR",
            )

        manager = self.repo.get_by_id(payload.manager_id)
        if not manager or not manager.is_active or manager.role.code not in ("MANAGER", "ADMIN"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User ID {payload.manager_id} is not an active Manager",
            )

        # Close existing active assignment if any
        self.repo.close_active_assignment(mr_id, updated_by_user_id=current_user.id)

        # Create new assignment
        assignment = self.repo.create_assignment(
            manager_id=manager.id,
            mr_id=mr.id,
            assigned_by_user_id=current_user.id,
        )

        self._log_audit(
            current_user.id,
            "MANAGER_ASSIGNED",
            "manager_mr_assignments",
            assignment.id,
            {"manager_id": str(manager.id), "mr_id": str(mr.id)},
        )
        self.db.commit()
        self.db.refresh(assignment)

        return ManagerMRAssignmentResponse(
            id=assignment.id,
            manager_id=manager.id,
            manager_name=manager.full_name,
            mr_id=mr.id,
            mr_name=mr.full_name,
            assigned_at=assignment.assigned_at,
            unassigned_at=assignment.unassigned_at,
            is_active=assignment.unassigned_at is None,
        )

    def get_assignment_history(self, mr_id: int) -> list[ManagerMRAssignmentResponse]:
        """Get complete manager assignment history for an MR."""
        mr = self.repo.get_by_id(mr_id)
        if not mr:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {mr_id} not found",
            )

        records = self.repo.get_assignment_history(mr_id)
        results: list[ManagerMRAssignmentResponse] = []
        for r in records:
            mgr = self.repo.get_by_id(r.manager_id)
            mgr_name = mgr.full_name if mgr else f"Manager #{r.manager_id}"
            results.append(
                ManagerMRAssignmentResponse(
                    id=r.id,
                    manager_id=r.manager_id,
                    manager_name=mgr_name,
                    mr_id=mr.id,
                    mr_name=mr.full_name,
                    assigned_at=r.assigned_at,
                    unassigned_at=r.unassigned_at,
                    is_active=r.unassigned_at is None,
                )
            )
        return results

    def get_my_team(self, manager_user: User) -> list[UserResponse]:
        """Fetch active team members assigned to manager."""
        assignments = self.repo.get_active_assignments_for_manager(manager_user.id)
        mr_ids = [a.mr_id for a in assignments]
        by_id = {u.id: u for u in self.repo.get_users_by_ids(mr_ids)}
        managers = self.repo.get_active_managers_by_mr(mr_ids)
        team_mrs: list[UserResponse] = []
        for a in assignments:
            mr = by_id.get(a.mr_id)
            if mr and mr.is_active:
                team_mrs.append(self.to_user_response(mr, managers))
        return team_mrs

    def get_managers_list(self, current_user: User | None = None) -> list[ManagerSummary]:
        """Get list of active managers for dropdown selection (a Manager only ever sees themselves)."""
        managers = self.repo.get_users_by_role("MANAGER")
        admins = self.repo.get_users_by_role("ADMIN")
        all_eligible = managers + admins
        if current_user is not None and not (current_user.role and current_user.role.code in ("ADMIN", "ERP ADMIN")):
            all_eligible = [m for m in all_eligible if m.id == current_user.id]
        return [
            ManagerSummary(
                id=m.id,
                full_name=m.full_name,
                email=m.email,
                phone=m.phone,
            )
            for m in all_eligible
        ]

    def get_all_roles(self) -> list[RoleResponse]:
        """Get all available system roles."""
        roles = self.repo.get_all_roles()
        return [RoleResponse.model_validate(r) for r in roles]

    def create_role(self, payload: RoleCreate, user_id: int | None = None) -> RoleResponse:
        """Create a new role."""
        code = (
            payload.code
            or re.sub(r"[^A-Za-z0-9]+", "_", payload.name.strip()).upper()
        )[:50]
        existing = (
            self.db.query(Role)
            .filter(Role.code == code)
            .first()
        )
        if existing:
            if existing.is_deleted:
                existing.is_deleted = False
                existing.name = payload.name.strip()
                existing.description = payload.description.strip() if payload.description else None
                existing.updated_by = user_id
                self.db.commit()
                self.db.refresh(existing)
                return RoleResponse.model_validate(existing)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Role with code '{code}' already exists",
            )
        new_role = Role(
            name=payload.name.strip(),
            code=code,
            description=payload.description.strip() if payload.description else None,
            created_by=user_id,
        )
        self.db.add(new_role)
        self.db.commit()
        self.db.refresh(new_role)
        return RoleResponse.model_validate(new_role)

    def update_role(
        self, role_id: int, payload: RoleUpdate, user_id: int | None = None
    ) -> RoleResponse:
        """Update role metadata."""
        role = self.db.query(Role).filter(Role.id == role_id, Role.is_deleted == False).first()  # noqa: E712
        if not role:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Role with ID {role_id} not found",
            )
        if payload.name is not None and payload.name.strip():
            role.name = payload.name.strip()
        if payload.description is not None:
            role.description = payload.description.strip()
        if payload.is_active is not None:
            role.is_active = payload.is_active

        role.updated_by = user_id
        self.db.commit()
        self.db.refresh(role)
        return RoleResponse.model_validate(role)

    def delete_role(self, role_id: int, user_id: int | None = None) -> dict[str, str]:
        """Delete role with relational validation."""
        role = self.db.query(Role).filter(Role.id == role_id, Role.is_deleted == False).first()  # noqa: E712
        if not role:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Role with ID {role_id} not found",
            )
        protected_codes = ("ERP ADMIN", "ADMIN", "MANAGER", "MR")
        if role.code.upper() in protected_codes or role.name.upper() in protected_codes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"System role '{role.name}' is protected and cannot be deleted",
            )
        assigned_users_count = (
            self.db.query(User)
            .filter(User.role_id == role.id, User.is_deleted == False)  # noqa: E712
            .count()
        )
        if assigned_users_count > 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot delete role: {assigned_users_count} active user(s) are assigned to it.",
            )
        role.is_deleted = True
        role.is_active = False
        role.updated_by = user_id
        self.db.commit()
        return {"status": "success", "message": f"Role '{role.name}' deleted successfully"}

    def update_profile(self, current_user: User, payload: ProfileUpdateRequest) -> UserResponse:
        """Update current logged-in user profile."""
        if payload.full_name is not None and payload.full_name.strip():
            current_user.full_name = payload.full_name.strip()

        if payload.phone is not None:
            new_phone = payload.phone.strip() or None
            if mobile_match_key(new_phone) != mobile_match_key(current_user.phone):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Your registered mobile number is your sign-in ID; ask your administrator to change it.",
                )
            current_user.phone = new_phone

        if payload.profile_picture_file_id is not None:
            current_user.profile_picture_file_id = payload.profile_picture_file_id

        current_user.updated_by = current_user.id
        self.db.commit()
        self.db.refresh(current_user)
        return self.to_user_response(current_user)

    def _mapping_info(self, user_ids: list[int]) -> dict[int, dict[str, Any]]:
        """Active Territory-Hierarchy mapping (designation + territory) for each user, in one query."""
        if not user_ids:
            return {}
        from app.modules.hierarchy.models import EmployeeTerritoryMapping as Mapping
        from app.modules.masters.models import Designation, TerritoryMaster

        rows = (
            self.db.query(Mapping.employee_id, Mapping.designation_id, Designation.name, TerritoryMaster.name)
            .join(TerritoryMaster, TerritoryMaster.id == Mapping.territory_id)
            .outerjoin(Designation, Designation.id == Mapping.designation_id)
            .filter(Mapping.employee_id.in_(user_ids), Mapping.is_active == True)  # noqa: E712
            .all()
        )
        return {r[0]: {"designation_id": r[1], "designation": r[2], "territory": (r[3] or "").strip()} for r in rows}

    def to_user_response(
        self, user: User, managers: dict[int, User] | None = None, mapped: dict[int, dict[str, Any]] | None = None
    ) -> UserResponse:
        """Convert User model to UserResponse including manager and photo URL."""
        manager_summary: ManagerSummary | None = None
        # MR and Manager employees both report to a manager (managers report to a more senior manager)
        if user.role and user.role.code in ("MR", "MANAGER"):
            if managers is not None:
                mgr = managers.get(user.id)
            else:
                active_assignment = self.repo.get_active_assignment_for_mr(user.id)
                mgr = self.repo.get_by_id(active_assignment.manager_id) if active_assignment else None
            if mgr:
                manager_summary = ManagerSummary(
                    id=mgr.id,
                    full_name=mgr.full_name,
                    email=mgr.email,
                    phone=mgr.phone,
                )

        info = (mapped if mapped is not None else self._mapping_info([user.id])).get(user.id) or {}

        photo_url: str | None = None
        if user.profile_picture_file_id:
            prefix = self.settings.API_V1_PREFIX
            photo_url = f"{prefix}/files/{user.profile_picture_file_id}/download"

        territory_name: str | None = None
        hq_name: str | None = None
        city_name: str | None = None
        state_name: str | None = None

        if user.territory_assignments:
            active_ta = next(
                (ta for ta in user.territory_assignments if ta.unassigned_at is None),
                user.territory_assignments[0] if user.territory_assignments else None,
            )
            if active_ta and active_ta.territory:
                territory_name = active_ta.territory.name
                hq_name = active_ta.territory.headquarters
                city_name = active_ta.territory.headquarters or "Mumbai"
                state_name = "Maharashtra"

        reg_code: str | None = None
        profile_dict: dict[str, Any] | None = None
        if user.employee_profile:
            ep = user.employee_profile
            reg_code = ep.reg_code
            if not city_name and ep.city:
                city_name = ep.city
            if not state_name and ep.state:
                state_name = ep.state
            profile_dict = {
                "reg_code": ep.reg_code,
                "login_enabled": ep.login_enabled,
                "dob": ep.dob,
                "doj": ep.doj,
                "resignation_date": ep.resignation_date,
                "designation_status": ep.designation_status,
                "delay_days": ep.delay_days,
                "alt_phone": ep.alt_phone,
                "aadhar_no": ep.aadhar_no,
                "pan_no": ep.pan_no,
                "driving_license": ep.driving_license,
                "uan_no": ep.uan_no,
                "esic_no": ep.esic_no,
                "contact_person_name": ep.contact_person_name,
                "address_line1": ep.address_line1,
                "address_line2": ep.address_line2,
                "address_line3": ep.address_line3,
                "area_name": ep.area_name,
                "pincode": ep.pincode,
                "city": ep.city,
                "district": ep.district,
                "state_code": ep.state_code,
                "state": ep.state,
                "latitude": ep.latitude,
                "longitude": ep.longitude,
                "bank_account_no": ep.bank_account_no,
                "bank_beneficiary_name": ep.bank_beneficiary_name,
                "bank_branch": ep.bank_branch,
                "hq_allowance": ep.hq_allowance,
                "ex_allowance": ep.ex_allowance,
                "os_allowance": ep.os_allowance,
                "salary": ep.salary,
                "mobile_exp": ep.mobile_exp,
                "internet_exp": ep.internet_exp,
                "per_km_rate": ep.per_km_rate,
                "minimum_km": ep.minimum_km,
            }

        return UserResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            employee_code=user.employee_code,
            reg_code=reg_code,
            territory_name=territory_name or "Headquarters (Corporate)",
            hq_name=hq_name or territory_name or "Mumbai HQ",
            city_name=city_name or "Mumbai",
            state_name=state_name or "Maharashtra",
            phone=user.phone,
            role_id=user.role_id,
            role=RoleResponse.model_validate(user.role),
            is_active=user.is_active,
            force_password_change=user.force_password_change,
            failed_login_attempts=user.failed_login_attempts,
            locked_until=user.locked_until,
            last_login_at=user.last_login_at,
            profile_picture_file_id=user.profile_picture_file_id,
            profile_picture_url=photo_url,
            current_manager=manager_summary,
            designation=info.get("designation") or ("ADMIN" if user.role and user.role.code == "ADMIN" else None),
            designation_id=info.get("designation_id"),
            designation_status=user.employee_profile.designation_status if user.employee_profile else None,
            hierarchy_territory=info.get("territory"),
            profile=profile_dict,
            created_at=user.created_at,
            updated_at=user.updated_at,
        )

    def get_live_tracking(self, current_user: User) -> list[LiveTrackingItem]:
        """Last known REAL location (today's attendance punch) of the MRs the caller may see.

        Policy: ADMIN -> all active MRs; MANAGER -> only MRs with an active assignment to them;
        anyone else -> 403. Coordinates are never invented: no valid punch => ``coordinates=None``.
        """
        from app.core.timezone import format_ist, ist_today
        from app.core.visibility import ADMIN_CODES, visible_user_ids
        from app.modules.attendance.models import Attendance
        from app.modules.security.gps import valid_coordinates
        from app.modules.territories.models import Territory, UserTerritory

        role = current_user.role.code if current_user.role else ""
        if role not in ADMIN_CODES and role != "MANAGER":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Live tracking is not permitted for your role")

        query = (
            self.db.query(User)
            .join(Role, User.role_id == Role.id)
            .filter(User.is_active == True, Role.code == "MR")  # noqa: E712
        )
        if role == "MANAGER":
            team_ids = [i for i in (visible_user_ids(self.db, current_user) or []) if i != current_user.id]
            if not team_ids:
                return []
            query = query.filter(User.id.in_(team_ids))
        users = query.order_by(User.full_name).all()
        if not users:
            return []
        ids = [u.id for u in users]

        today = ist_today()
        attendance = {
            a.user_id: a
            for a in self.db.query(Attendance).filter(Attendance.user_id.in_(ids), Attendance.date == today).all()
        }
        terr_names: dict[int, str] = {}
        rows = (
            self.db.query(UserTerritory.user_id, Territory.name)
            .join(Territory, Territory.id == UserTerritory.territory_id)
            .filter(UserTerritory.user_id.in_(ids), UserTerritory.unassigned_at.is_(None))
            .order_by(UserTerritory.id)
            .all()
        )
        for uid, tname in rows:
            terr_names.setdefault(uid, tname)

        results: list[LiveTrackingItem] = []
        for u in users:
            att = attendance.get(u.id)
            points: list[tuple[str, datetime, float, float, float | None, str | None]] = []
            if att and att.check_in_time and valid_coordinates(att.check_in_latitude, att.check_in_longitude):
                points.append(("ATTENDANCE_IN", att.check_in_time, att.check_in_latitude, att.check_in_longitude,
                               att.check_in_accuracy, att.check_in_address))
            if att and att.check_out_time and valid_coordinates(att.check_out_latitude, att.check_out_longitude):
                points.append(("ATTENDANCE_OUT", att.check_out_time, att.check_out_latitude, att.check_out_longitude,
                               att.check_out_accuracy, att.check_out_address))
            if att and att.check_out_time:
                status_str = "PUNCHED OUT"
            elif att and att.check_in_time:
                status_str = "PUNCHED IN"
            else:
                status_str = "NOT PUNCHED IN"

            last = max(points, key=lambda p: p[1]) if points else None
            coords = LiveTrackingCoordinates(latitude=last[2], longitude=last[3]) if last else None
            results.append(
                LiveTrackingItem(
                    id=u.id,
                    name=u.full_name,
                    hq=terr_names.get(u.id, "-"),
                    avatar_url=u.profile_picture_url,
                    status=status_str,
                    address=last[5] if last else None,
                    coordinates=coords,
                    location_status="AVAILABLE" if last else "UNAVAILABLE",
                    source=last[0] if last else None,  # type: ignore[arg-type]
                    accuracy_m=last[4] if last else None,
                    last_updated=format_ist(last[1], "%d-%m-%Y %I:%M %p") if last else "Location unavailable",
                    last_updated_at=last[1].replace(tzinfo=UTC) if last else None,
                    route_history=[LiveTrackingCoordinates(latitude=p[2], longitude=p[3]) for p in points],
                )
            )
        self._audit_live_tracking_view(current_user, len(results))
        return results

    def _audit_live_tracking_view(self, current_user: User, count: int) -> None:
        """Record that a manager/admin viewed employee locations (privacy audit)."""
        try:
            self.db.add(
                AuditLog(
                    user_id=current_user.id,
                    module="TRACKING",
                    action="VIEW_LIVE_TRACKING",
                    entity_type="live_tracking",
                    summary=f"Viewed live locations of {count} MR(s)",
                )
            )
            self.db.commit()
        except Exception:  # auditing must never break the read
            self.db.rollback()

    def _log_audit(
        self,
        actor_id: int,
        action: str,
        entity_name: str,
        entity_id: int,
        details: dict[str, str | None],
    ) -> None:
        """Create audit log entry."""
        log = AuditLog(
            user_id=actor_id,
            action=action,
            entity_type=entity_name,
            entity_id=str(entity_id),
            details=str(details),
        )
        self.db.add(log)

    def get_users_summary(self, current_user: User | None = None) -> dict[str, int]:
        """Summary metrics for Employee Master, limited to the accounts the caller may see."""
        from app.core.visibility import visible_user_ids

        query = self.db.query(User).filter(User.is_deleted == False)  # noqa: E712
        if current_user is not None:
            scope = visible_user_ids(self.db, current_user)  # None = whole organisation (Admin)
            if scope is not None:
                query = query.filter(User.id.in_(scope or [0]))
        total = query.count()
        active = query.filter(User.is_active == True).count()  # noqa: E712
        return {
            "total_subscriptions": total,
            "active_subscriptions": active,
            "pending_subscriptions": max(0, total - active),
        }

    def force_logout(self, user_id: int, admin_id: int) -> dict[str, Any]:
        """Revoke all sessions and active tokens for the specified user."""
        from app.modules.auth.models import RefreshToken

        user = self.repo.get_by_id(user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"User with ID {user_id} not found",
            )

        self.db.query(RefreshToken).filter(RefreshToken.user_id == user_id).update(
            {"is_revoked": True}
        )
        self._log_audit(
            actor_id=admin_id,
            action="FORCE_LOGOUT",
            entity_name="users",
            entity_id=user_id,
            details={"email": user.email, "full_name": user.full_name},
        )
        self.db.commit()
        return {
            "success": True,
            "message": f"All sessions terminated successfully for {user.full_name}",
            "user_id": user_id,
        }
