"""Who may read whose operational records (visits, attendance) - shared by list endpoints."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.modules.users.models import ManagerMRAssignment, User

ADMIN_CODES = ("ADMIN", "ERP ADMIN", "SUPERADMIN")


def active_team_mr_ids(db: Session, manager_id: int) -> list[int]:
    """MR ids currently assigned to ``manager_id``.

    A link counts only while it is open: ``is_active`` set, not deleted and ``unassigned_at`` empty. Older code
    closed a link by setting just ``unassigned_at``, so checking ``is_active`` alone kept a previous Manager's
    access after a reassignment.
    """
    return [
        row[0]
        for row in db.query(ManagerMRAssignment.mr_id)
        .filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.is_deleted == False,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .all()
    ]


def is_active_team_member(db: Session, manager_id: int, mr_id: int) -> bool:
    """True when ``mr_id`` is currently assigned to ``manager_id`` (same rule as ``active_team_mr_ids``)."""
    return (
        db.query(ManagerMRAssignment.id)
        .filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.mr_id == mr_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.is_deleted == False,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .first()
        is not None
    )


def resolve_record_scope(
    db: Session,
    current_user: User,
    requested_user_id: int | None,
) -> tuple[int | None, list[int] | None]:
    """Return ``(single_user_id, allowed_user_ids)`` filters for a list query.

    * ADMIN: any requested user, or everyone.
    * MANAGER: themselves and their active team only. Asking for someone else is 403; with no
      request the list is limited to that set.
    * everyone else (MR): always their own records, whatever was requested.
    """
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return requested_user_id, None
    if role == "MANAGER":
        team = active_team_mr_ids(db, current_user.id)
        allowed = [current_user.id, *team]
        if requested_user_id is not None:
            if requested_user_id not in allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="That employee is outside your team.",
                )
            return requested_user_id, None
        return None, allowed
    return current_user.id, None


def can_view_user(db: Session, current_user: User, owner_id: int | None) -> bool:
    """True when ``current_user`` may see records owned by ``owner_id`` (self, own active team, or admin)."""
    if owner_id is None:
        return False
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES or owner_id == current_user.id:
        return True
    if role == "MANAGER":
        return is_active_team_member(db, current_user.id, owner_id)
    return False


def visible_user_ids(db: Session, current_user: User) -> list[int] | None:
    """User ids whose records ``current_user`` may list: ``None`` = everyone (admin), else self (+ team for managers)."""
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return None
    if role == "MANAGER":
        team = active_team_mr_ids(db, current_user.id)
        return [current_user.id, *team]
    return [current_user.id]
