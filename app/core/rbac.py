"""Strict, default-deny role policy for every state-changing API request.

Final policy (three roles only):

* ADMIN   - organisation-wide view / create / edit / delete / approval management.
* MANAGER - everything an MR can do for themselves (punch in/out, visits, customers, meetings, DCR, leave/tour
            requests ...) PLUS their assigned team: view it and approve/reject its submissions. Team scope is enforced
            in the services / ``core.visibility``. No edit or delete of any record, own or team.
* MR      - own data only; view + submit (attendance, visits, reports, leave/tour requests). No edit/delete/approve.
* Edit and delete are ADMIN only (every PUT/PATCH/DELETE is refused to MANAGER and MR by default-deny).

This module is the *first* gate: any POST/PUT/PATCH/DELETE that is not explicitly listed for the caller's role
is refused with HTTP 403 - so a newly added endpoint is admin-only until someone deliberately opens it up.
The second gate (ownership / manager-to-MR assignment) lives in the services and ``core.visibility``.
Frontend hiding of buttons is a convenience only.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from fastapi import Depends, HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, object_session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.audit.service import AuditService
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.users.models import User

ADMIN_ROLES = frozenset({"ADMIN", "ERP ADMIN"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Personal / non-business actions every signed-in role may perform on its own account or inbox.
# (Reports are POST only because they carry filters; they read data and are scoped in the service.)
COMMON: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/notifications/{}/read"),
        ("POST", "/notifications/read-all"),
        ("POST", "/notifications/device-token"),
        ("POST", "/notifications/device-token/unregister"),
        ("DELETE", "/notifications/{}"),
        ("POST", "/reports/{}/run"),
        ("POST", "/reports/{}/export"),
        ("POST", "/security/device-status"),
        # Own account settings (name/phone/avatar). Role, permissions and manager link are not editable here.
        ("PUT", "/users/me/profile"),
    }
)

# Submission workflows: create-only, always as the authenticated user.
MR_SUBMIT: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/attendance/check-in"),
        ("POST", "/attendance/check-out"),
        ("POST", "/attendance/pending-punch-out"),  # close a forgotten previous day (own record only)
        ("POST", "/dcr/visits"),
        ("POST", "/dcr/visits/{}/photo"),
        ("POST", "/dcr/follow-ups"),
        ("POST", "/dcr/follow-ups/{}/complete"),
        ("POST", "/leaves"),
        ("POST", "/meetings"),
        ("POST", "/deviations"),
        # Monthly Tour Plan v2: an MR and a Manager each plan their OWN month (the service ties it to the caller)
        ("PUT", "/tour-plans/me/{}/{}"),
        ("POST", "/tour-plans/me/{}/{}/submit"),
        ("POST", "/tour-plans/area-requests"),
        ("POST", "/tour-plans/area-requests/{}/withdraw"),
        ("POST", "/tour-plans/entries/{}/change-requests"),
        ("POST", "/meetings/{}/submit"),
        # Tasks: the assignee works their own task (the service checks it is assigned to the caller)
        ("POST", "/tasks/{}/start"),
        ("POST", "/tasks/{}/progress"),
        ("POST", "/tasks/{}/submit"),
        ("POST", "/tasks/{}/complete"),  # older apps: now submits for review
        ("POST", "/tasks/{}/comments"),
        ("POST", "/files/upload"),
        # A rep may register a new customer they meet in the field (create only; edit/delete stay Admin-only)
        ("POST", "/customers/doctors"),
        ("POST", "/customers/chemists"),
        ("POST", "/customers/stockists"),
        ("POST", "/customers/hospitals"),
    }
)

# Decisions on other people's submissions (the service additionally limits a manager to their assigned MRs).
MANAGER_DECIDE: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/approvals/{}/decision"),
        ("POST", "/approvals/reviews/{}/{}/decision"),
        ("POST", "/meetings/{}/approve"),
        ("POST", "/meetings/{}/reject"),
        ("POST", "/deviations/{}/approve"),
        ("POST", "/deviations/{}/reject"),
        # a Manager decides their own team's MR plans (the service checks the active team and forbids self-approval)
        ("POST", "/tour-plans/{}/approve"),
        ("POST", "/tour-plans/{}/reject"),
        ("POST", "/tour-plans/{}/return"),
        # D3 (2026-12-14): an MR's area change request is decided by the MR's current Manager (service checks the team)
        ("POST", "/tour-plans/change-requests/{}/decide"),
        # Tasks: a Manager assigns to their own active MRs and reviews tasks they assigned (service checks both)
        ("POST", "/tasks"),
        ("POST", "/tasks/{}/review"),
        # Announcements to the Manager's own reporting subtree (the service works out and limits the recipients)
        ("POST", "/notifications/broadcasts"),
        ("POST", "/notifications/broadcasts/preview"),
    }
)

ROLE_ALLOWED: dict[str, frozenset[tuple[str, str]]] = {
    "MANAGER": COMMON | MR_SUBMIT | MANAGER_DECIDE,
    "MR": COMMON | MR_SUBMIT,
}

# Permission codes a role may *carry* under the final policy. Database role-permission rows may still list
# older, broader grants; they are filtered here so the API, the web admin and the mobile app all agree.
MR_SUBMIT_PERMISSIONS = frozenset(
    {
        "attendance:checkin",
        "dcr:write",
        "tours:write",
        "leaves:write",
        "meetings:write",
        "customers:write",
    }
)


# Approvals a Manager decides for their own team (team scope is checked in the services). Like the submit set,
# this is policy, so it does not depend on the MANAGER role's database rows listing each code.
MANAGER_APPROVE_PERMISSIONS = frozenset(
    {
        "leaves:approve",
        "tours:approve",
        "dcr:approve",
    }
)


def effective_permissions(role_code: str, permissions: list[str] | set[str]) -> list[str]:
    """Policy-filtered permission list: ADMIN keeps all; MANAGER = MR submit set + view + approve; MR = view + submit."""
    if role_code in ADMIN_ROLES:
        return sorted(permissions)
    if role_code == "MANAGER":
        keep = [p for p in permissions if p.endswith(":read") or p.endswith(":approve") or p.startswith("auth:")]
        # a Manager has every operational (submit) permission an MR has; this does not depend on stale role rows
        keep = sorted({*keep, *MR_SUBMIT_PERMISSIONS, *MANAGER_APPROVE_PERMISSIONS})
    elif role_code == "MR":
        keep = [p for p in permissions if p.endswith(":read") or p.startswith("auth:")]
        # an MR always carries the submit set (check-in, visits, new customer ...), like a Manager does;
        # it must not depend on whether the MR role's database rows happen to list each one
        keep = sorted({*keep, *MR_SUBMIT_PERMISSIONS})
    else:
        keep = [
            p
            for p in permissions
            if p.endswith(":read") or p.startswith("auth:") or p in MR_SUBMIT_PERMISSIONS
        ]
    return sorted(keep)


_PARAM = re.compile(r"\{[^}]+\}")
_PREFIX = "/api/v1"


def normalise(path: str) -> str:
    """``/api/v1/tasks/{task_id}/complete`` -> ``/tasks/{}/complete``."""
    if path.startswith(_PREFIX):
        path = path[len(_PREFIX) :]
    return _PARAM.sub("{}", path).rstrip("/") or "/"


def is_allowed(role_code: str, method: str, path: str) -> bool:
    """Pure policy decision (used by the dependency and directly by tests)."""
    if role_code in ADMIN_ROLES:
        return True
    if method.upper() in SAFE_METHODS:
        return True
    return (method.upper(), normalise(path)) in ROLE_ALLOWED.get(role_code, COMMON)


_optional_bearer = HTTPBearer(auto_error=False)

# Admin POSTs that only read or manage the admin's own inbox/session - no audit entry needed.
NOT_AUDITED: frozenset[str] = frozenset(
    {
        "/reports/{}/run",
        "/reports/{}/export",
        "/notifications/{}/read",
        "/notifications/read-all",
        "/notifications/device-token",
        "/notifications/device-token/unregister",
        "/notifications/broadcasts",  # audited by the service, with the audience
        "/notifications/broadcasts/preview",
        "/security/device-status",
        "/audit/logs/export",  # audited by its own handler
        "/mappings/preview",
        "/admin/visits/delete-preview",
        # audited by the service in the same transaction, with before/after values
        "/app-version/releases",
        "/app-version/releases/{}",
        "/app-version/releases/{}/publish",
        "/app-version/releases/{}/deactivate",
        "/app-version/releases/{}/retire",
        "/app-version/policies/{}",
    }
)

_METHOD_ACTION = {"POST": "CREATE_OR_ACTION", "PUT": "UPDATE", "PATCH": "UPDATE", "DELETE": "DELETE"}


def _audit_admin_write(db: Session, request: Request, admin: User, route: str) -> None:
    """Immutable audit entry for every successful Admin modification (who, what, which record, when, from where)."""
    try:
        entity_id = next(iter(request.path_params.values()), None)
        AuditService.record(
            db,
            user_id=admin.id,
            module="ADMIN",
            action=_METHOD_ACTION.get(request.method.upper(), request.method.upper()),
            entity_type=route.strip("/").split("/")[0] or None,
            entity_id=str(entity_id) if entity_id is not None else None,
            request_id=getattr(admin, "request_id", None),
            summary=f"Admin {admin.id} {request.method.upper()} {route}",
            details=f"route={route}",
            ip_address=getattr(admin, "request_ip", None),
            user_agent=request.headers.get("user-agent"),
        )
        db.commit()
    except Exception:  # an audit failure must not turn a completed request into an error
        db.rollback()


def enforce_role_policy(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(_optional_bearer),
    db: Session = Depends(get_db),
) -> Iterator[User | None]:
    """Router-level dependency: default-deny for mutating requests by MANAGER and MR.

    Read-only requests pass straight through (their own dependencies authenticate and scope them), so
    deliberately public GET endpoints keep working.
    """
    if request.method.upper() in SAFE_METHODS:
        yield None
        return
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    current_user = get_current_user(request, credentials, db)
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path)
    role_code = current_user.role.code if current_user.role else ""
    if is_allowed(role_code, request.method, route_path):
        yield current_user
        # Reached only when the endpoint finished without raising: record the Admin modification.
        if role_code in ADMIN_ROLES and normalise(route_path) not in NOT_AUDITED:
            _audit_admin_write(db, request, current_user, normalise(route_path))
        return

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
                description=f"{role_code} blocked from {request.method} {normalise(route_path)}",
                metadata={"role": role_code, "method": request.method, "route": normalise(route_path)},
                commit=True,
            )
        except Exception:
            db.rollback()
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Your role is not permitted to perform this action.",
    )
