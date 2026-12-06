import logging
import secrets
from datetime import UTC, datetime

from sqlalchemy.orm import Session

import app.db  # noqa: F401
from app.common.validators import mobile_match_key
from app.core.security import hash_password
from app.db.session import SessionLocal
from app.modules.users.models import (
    EmployeeProfile,
    ManagerMRAssignment,
    Permission,
    Role,
    RolePermission,
    User,
)

logger = logging.getLogger(__name__)

INITIAL_ROLES = [
    {
        "code": "ADMIN",
        "name": "System Administrator",
        "description": "Head office superuser with full system access across all modules",
    },
    {
        "code": "MANAGER",
        "name": "Regional Manager",
        "description": "Area and regional manager overseeing assigned MR team members",
    },
    {
        "code": "MR",
        "name": "Medical Representative",
        "description": "Field force representative executing doctor visits, DCR, and orders",
    },
]

INITIAL_PERMISSIONS = [
    # Auth
    {"code": "auth:me", "module": "auth", "description": "View own profile and active permissions"},
    # Users
    {"code": "users:read", "module": "users", "description": "View user accounts and profiles"},
    {"code": "users:write", "module": "users", "description": "Create and update user accounts"},
    {
        "code": "users:manage_roles",
        "module": "users",
        "description": "Manage user role assignments",
    },
    # Customers
    {
        "code": "customers:read",
        "module": "customers",
        "description": "View doctors, hospitals, chemists, stockists",
    },
    {
        "code": "customers:write",
        "module": "customers",
        "description": "Create or update customer records",
    },
    # DCR & Attendance
    {
        "code": "attendance:checkin",
        "module": "attendance",
        "description": "Perform daily check-in and checkout",
    },
    {"code": "dcr:read", "module": "dcr", "description": "View daily call reports"},
    {"code": "dcr:write", "module": "dcr", "description": "Submit and edit daily call reports"},
    # Approvals (Tour, Leave)
    {"code": "tours:read", "module": "tours", "description": "View tour plans"},
    {"code": "tours:write", "module": "tours", "description": "Submit tour plans"},
    {"code": "tours:approve", "module": "tours", "description": "Approve or reject tour plans"},
    {"code": "leaves:read", "module": "leaves", "description": "View leave requests"},
    {"code": "leaves:write", "module": "leaves", "description": "Submit leave requests"},
    {"code": "leaves:approve", "module": "leaves", "description": "Approve or reject leaves"},
    # Tasks & Reports
    {"code": "tasks:read", "module": "tasks", "description": "View tasks"},
    {"code": "tasks:write", "module": "tasks", "description": "Create and update tasks"},
    {"code": "reports:read", "module": "reports", "description": "View analytics and reports"},
    # Security monitoring (ADMIN only)
    {"code": "security:read", "module": "security", "description": "View security events, devices and GPS evidence"},
    {"code": "security:manage", "module": "security", "description": "Block devices and revoke user sessions"},
]

# --- Approved mock accounts -------------------------------------------------------------------------------
# The ONLY user accounts the development system is seeded with: 1 Admin, 4 Managers, 10 MRs. Everyone signs in
# with Registration Code + mobile (there is no password). MED01 / 8238848764 is the permanent Admin.
# Mobiles are obvious test numbers (71000 000xx); the seeder refuses to continue if any is already used by
# somebody else.
MOCK_ADMIN = {
    "reg_code": "MED01",
    "name": "System Administrator",
    "email": "admin@mediatehealthcare.com",
    "mobile": "8238848764",
    "role_code": "ADMIN",
}
MOCK_MANAGERS = [
    {
        "reg_code": f"MED{n + 1:02d}",
        "name": f"Test Manager {n:02d}",
        "email": f"mock.manager{n:02d}@mediatehealthcare.com",
        "mobile": f"710000000{n}",
        "role_code": "MANAGER",
    }
    for n in range(1, 5)
]
# MR n reports to the manager in MOCK_MR_MANAGER[n-1] (1-based manager number)
MOCK_MR_MANAGER = [1, 1, 1, 2, 2, 2, 3, 3, 4, 4]
MOCK_MRS = [
    {
        "reg_code": f"MED{n + 5:02d}",
        "name": f"Test MR {n:02d}",
        "email": f"mock.mr{n:02d}@mediatehealthcare.com",
        "mobile": f"71000001{n:02d}",
        "role_code": "MR",
        "manager": MOCK_MANAGERS[MOCK_MR_MANAGER[n - 1] - 1]["reg_code"],
    }
    for n in range(1, 11)
]
MOCK_ACCOUNTS = [MOCK_ADMIN, *MOCK_MANAGERS, *MOCK_MRS]


def seed_database(db: Session, *, with_accounts: bool = True) -> None:
    """Seed roles, permissions and (unless ``with_accounts`` is False) the approved mock accounts."""
    # 1. Seed Roles
    role_map: dict[str, Role] = {}
    for role_data in INITIAL_ROLES:
        role = db.query(Role).filter(Role.code == role_data["code"]).first()
        if not role:
            role = Role(
                code=role_data["code"],
                name=role_data["name"],
                description=role_data["description"],
            )
            db.add(role)
            db.flush()
            logger.info("Seeded role: %s", role.code)
        role_map[role.code] = role

    # 2. Seed Permissions
    perm_map: dict[str, Permission] = {}
    for perm_data in INITIAL_PERMISSIONS:
        perm = db.query(Permission).filter(Permission.code == perm_data["code"]).first()
        if not perm:
            perm = Permission(
                code=perm_data["code"],
                module=perm_data["module"],
                description=perm_data["description"],
            )
            db.add(perm)
            db.flush()
        perm_map[perm.code] = perm

    # 3. Associate Permissions to Roles
    # ADMIN gets all permissions
    admin_role = role_map["ADMIN"]
    existing_admin_perm_ids = {
        rp.permission_id
        for rp in db.query(RolePermission).filter(RolePermission.role_id == admin_role.id).all()
    }
    for perm in perm_map.values():
        if perm.id not in existing_admin_perm_ids:
            db.add(RolePermission(role_id=admin_role.id, permission_id=perm.id))

    # MANAGER permissions
    manager_perms = [
        "auth:me",
        "users:read",
        "customers:read",
        "customers:write",
        "dcr:read",
        "attendance:checkin",
        "tours:read",
        "tours:approve",
        "leaves:read",
        "leaves:approve",
        "tasks:read",
        "tasks:write",
        "reports:read",
    ]
    manager_role = role_map["MANAGER"]
    existing_mgr_perm_ids = {
        rp.permission_id
        for rp in db.query(RolePermission).filter(RolePermission.role_id == manager_role.id).all()
    }
    for code in manager_perms:
        perm = perm_map.get(code)
        if perm and perm.id not in existing_mgr_perm_ids:
            db.add(RolePermission(role_id=manager_role.id, permission_id=perm.id))

    # MR permissions
    mr_perms = [
        "auth:me",
        "customers:read",
        "customers:write",
        "dcr:read",
        "dcr:write",
        "attendance:checkin",
        "tours:read",
        "tours:write",
        "leaves:read",
        "leaves:write",
        "tasks:read",
    ]
    mr_role = role_map["MR"]
    existing_mr_perm_ids = {
        rp.permission_id
        for rp in db.query(RolePermission).filter(RolePermission.role_id == mr_role.id).all()
    }
    for code in mr_perms:
        perm = perm_map.get(code)
        if perm and perm.id not in existing_mr_perm_ids:
            db.add(RolePermission(role_id=mr_role.id, permission_id=perm.id))

    db.flush()

    db.commit()

    if with_accounts:
        seed_mock_accounts(db)

    logger.info("Seeding completed successfully.")


def _mobile_key(value: str | None) -> str:
    return mobile_match_key(value) or ""


def seed_mock_accounts(db: Session, *, commit: bool = True) -> dict[str, int]:
    """Make the database hold exactly the approved mock accounts. Safe to run repeatedly.

    Accounts are found by Registration Code (then by e-mail), so existing User / Employee ids are kept and
    nothing is duplicated. Name, role, mobile and active state are brought back to the approved values and
    each MR gets exactly one active manager assignment. Other users are never touched here; use
    ``scripts/cleanup_dev_users.py`` to retire them.
    """
    roles = {r.code: r for r in db.query(Role).all()}
    stats = {"created": 0, "updated": 0, "unchanged": 0}
    by_code: dict[str, User] = {}

    # mobile numbers must not belong to anyone else
    live_users = db.query(User).filter(User.phone.is_not(None), User.is_deleted == False).all()
    for acc in MOCK_ACCOUNTS:
        key = _mobile_key(acc["mobile"])
        for other in live_users:
            if _mobile_key(other.phone) == key:
                owner = other.employee_profile.reg_code if other.employee_profile else None
                if owner != acc["reg_code"] and other.email != acc["email"]:
                    raise RuntimeError(f"mock mobile for {acc['reg_code']} is already used by user id {other.id}")

    for acc in MOCK_ACCOUNTS:
        user = db.query(User).filter(User.registration_code == acc["reg_code"]).first() or (
            db.query(User).filter(User.email == acc["email"]).first()
        )
        role = roles[acc["role_code"]]
        if user is None:
            user = User(
                email=acc["email"],
                full_name=acc["name"],
                phone=acc["mobile"],
                hashed_password=hash_password(secrets.token_urlsafe(32)),  # nobody signs in with a password
                role_id=role.id,
                is_active=True,
                force_password_change=False,
            )
            db.add(user)
            db.flush()
            created, changed = True, False
        else:
            created, changed = False, False
            for attr, value in (
                ("full_name", acc["name"]),
                ("phone", acc["mobile"]),
                ("role_id", role.id),
                ("is_active", True),
                ("is_deleted", False),
            ):
                if getattr(user, attr) != value:
                    setattr(user, attr, value)
                    changed = True
        if user.registration_code != acc["reg_code"]:
            user.registration_code = acc["reg_code"]
            changed = True
        profile = user.employee_profile or db.query(EmployeeProfile).filter_by(user_id=user.id).first()
        if profile is None:
            profile = EmployeeProfile(user_id=user.id)
            db.add(profile)
            changed = True
        if not profile.login_enabled:
            profile.login_enabled = True
            changed = True
        db.flush()
        if created:
            stats["created"] += 1
        elif changed:
            stats["updated"] += 1
        else:
            stats["unchanged"] += 1
        by_code[acc["reg_code"]] = user

    # exactly one active manager per MR
    for acc in MOCK_MRS:
        mr, manager = by_code[acc["reg_code"]], by_code[acc["manager"]]
        active = (
            db.query(ManagerMRAssignment)
            .filter(ManagerMRAssignment.mr_id == mr.id, ManagerMRAssignment.unassigned_at.is_(None))
            .all()
        )
        keep = next((a for a in active if a.manager_id == manager.id), None)
        for a in active:
            if a is not keep:
                a.unassigned_at = datetime.now(UTC).replace(tzinfo=None)
        if keep is None:
            db.add(ManagerMRAssignment(manager_id=manager.id, mr_id=mr.id))
    if commit:
        db.commit()
    logger.info("Mock accounts ready: %s", stats)
    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    session = SessionLocal()
    try:
        seed_database(session)
    finally:
        session.close()
