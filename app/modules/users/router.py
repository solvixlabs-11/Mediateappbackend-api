"""Users and Team HTTP endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, require_permission
from app.core.visibility import can_view_user
from app.db.session import get_db
from app.modules.users.models import User
from app.modules.users.schemas import (
    AssignManagerRequest,
    ForceLogoutResponse,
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
    UserSummaryResponse,
    UserUpdate,
)
from app.modules.users.service import UserService

router = APIRouter(prefix="/users", tags=["Users"])


@router.get(
    "/roles",
    response_model=list[RoleResponse],
    summary="Get all system roles",
)
def get_roles(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[RoleResponse]:
    """List available system roles."""
    service = UserService(db)
    return service.get_all_roles()


@router.post(
    "/roles",
    response_model=RoleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new role (Admin)",
)
def create_role(
    payload: RoleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> RoleResponse:
    """Create a new role."""
    service = UserService(db)
    return service.create_role(payload, user_id=current_user.id)


@router.put(
    "/roles/{role_id}",
    response_model=RoleResponse,
    summary="Update role (Admin)",
)
def update_role(
    role_id: int,
    payload: RoleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> RoleResponse:
    """Update role metadata."""
    service = UserService(db)
    return service.update_role(role_id, payload, user_id=current_user.id)


@router.delete(
    "/roles/{role_id}",
    summary="Delete role (Admin)",
)
def delete_role(
    role_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> dict[str, str]:
    """Delete a role."""
    service = UserService(db)
    return service.delete_role(role_id, user_id=current_user.id)


@router.get(
    "/summary",
    response_model=UserSummaryResponse,
    summary="Get user subscription metrics",
)
def get_users_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> UserSummaryResponse:
    """Get total, active, and pending user subscription counts for Employee Master."""
    service = UserService(db)
    return service.get_users_summary(current_user)


@router.get(
    "/managers",
    response_model=list[ManagerSummary],
    summary="List active managers for assignment",
)
def list_managers(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> list[ManagerSummary]:
    """List eligible managers and administrators for MR assignment."""
    service = UserService(db)
    return service.get_managers_list(current_user)


@router.get(
    "/login-mappings/issues",
    response_model=list[LoginMappingIssue],
    summary="Registration Code / mobile mapping problems (Admin)",
    description="Missing, invalid or duplicate MR Registration Codes and mobile numbers that block MR sign-in.",
)
def list_login_mapping_issues(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> list[LoginMappingIssue]:
    return UserService(db).list_login_mapping_issues()


@router.get(
    "/next-reg-code",
    response_model=NextRegCodeResponse,
    summary="Next free MR Registration Code (Admin)",
    description="The next code in the MED sequence (MED01, MED02, ...), used to prefill a new MR.",
)
def get_next_reg_code(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> NextRegCodeResponse:
    return UserService(db).next_reg_code()


@router.get(
    "/my-team",
    response_model=list[UserResponse],
    summary="Get manager's active team members",
)
def get_my_team(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> list[UserResponse]:
    """List active MRs assigned to current logged-in manager."""
    service = UserService(db)
    return service.get_my_team(current_user)


@router.get(
    "/live-tracking",
    response_model=list[LiveTrackingItem],
    summary="Last known real location of the MRs the caller may see (ADMIN: all, MANAGER: assigned MRs)",
)
def get_live_tracking_data(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[LiveTrackingItem]:
    """Role-scoped; MR gets 403; coordinates come only from real attendance punches (null when unavailable)."""
    service = UserService(db)
    return service.get_live_tracking(current_user)


@router.get(
    "/me/profile",
    response_model=UserResponse,
    summary="Get current user profile with manager info",
)
def get_my_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    """Get full profile details for logged-in user including manager and avatar."""
    service = UserService(db)
    return service.to_user_response(current_user)


@router.put(
    "/me/profile",
    response_model=UserResponse,
    summary="Update current user profile",
)
def update_my_profile(
    payload: ProfileUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> UserResponse:
    """Self-service profile update (name, phone, avatar)."""
    service = UserService(db)
    return service.update_profile(current_user, payload)


@router.get(
    "",
    response_model=UserListResponse,
    summary="List users with data scoping and filters",
)
def list_users(
    role: str | None = Query(default=None, description="Filter by role code (ADMIN, MANAGER, MR)"),
    search: str | None = Query(default=None, description="Search by name, email, or phone"),
    is_active: bool | None = Query(default=None, description="Filter active/inactive"),
    resigned: bool | None = Query(
        default=None, description="true = only former employees (Employee Records), false = exclude them, omit = all"
    ),
    page: int = Query(default=1, ge=1, description="Page number"),
    page_size: int = Query(default=50, ge=1, le=100, description="Items per page"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> UserListResponse:
    """Fetch paginated, role-scoped list of user accounts."""
    service = UserService(db)
    return service.list_users(
        current_user=current_user,
        role_code=role,
        search=search,
        is_active=is_active,
        resigned=resigned,
        page=page,
        page_size=page_size,
    )


@router.post(
    "",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create user account (Admin only)",
)
def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> UserResponse:
    """Create a new user account with role and optional manager assignment."""
    service = UserService(db)
    return service.create_user(payload, current_user)


@router.get(
    "/{user_id}",
    response_model=UserResponse,
    summary="Get user details by ID",
)
def get_user_details(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> UserResponse:
    """Get user details by ID respecting team scope."""
    service = UserService(db)
    return service.get_user_by_id(user_id, current_user)


@router.put(
    "/{user_id}",
    response_model=UserResponse,
    summary="Update user account",
)
def update_user(
    user_id: int,
    payload: UserUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> UserResponse:
    """Update user account attributes."""
    service = UserService(db)
    return service.update_user(user_id, payload, current_user)


@router.patch(
    "/{user_id}/status",
    response_model=UserResponse,
    summary="Activate or deactivate user account (BR-14)",
)
def update_user_status(
    user_id: int,
    payload: UserStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> UserResponse:
    """Activate or deactivate user. Deactivating revokes all active tokens immediately."""
    service = UserService(db)
    return service.update_status(user_id, payload, current_user)


@router.post(
    "/{user_id}/assign-manager",
    response_model=ManagerMRAssignmentResponse,
    summary="Assign MR to a Manager with history",
)
def assign_manager(
    user_id: int,
    payload: AssignManagerRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:manage_roles")),
) -> ManagerMRAssignmentResponse:
    """Assign an MR to a manager. Replaces active assignment while preserving history."""
    service = UserService(db)
    return service.assign_manager(user_id, payload, current_user)


@router.get(
    "/{user_id}/assignments",
    response_model=list[ManagerMRAssignmentResponse],
    summary="Get manager assignment history for MR",
)
def get_assignment_history(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:read")),
) -> list[ManagerMRAssignmentResponse]:
    """Retrieve full manager assignment audit history for an MR (own team only for managers)."""
    if not can_view_user(db, current_user, user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"User with ID {user_id} not found")
    service = UserService(db)
    return service.get_assignment_history(user_id)


@router.post(
    "/{user_id}/force-logout",
    response_model=ForceLogoutResponse,
    summary="Force logout user by terminating all active sessions",
)
def force_logout_user(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> ForceLogoutResponse:
    """Terminate all active refresh tokens and sessions for an employee."""
    service = UserService(db)
    return service.force_logout(user_id=user_id, admin_id=current_user.id)
