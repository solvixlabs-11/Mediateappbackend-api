"""Who may read whose operational records (visits, attendance) - shared by list endpoints."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.modules.users.models import ManagerMRAssignment, User

ADMIN_CODES = ("ADMIN", "ERP ADMIN", "SUPERADMIN")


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
        team = [
            row[0]
            for row in db.query(ManagerMRAssignment.mr_id)
            .filter(
                ManagerMRAssignment.manager_id == current_user.id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
            )
            .all()
        ]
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
        return (
            db.query(ManagerMRAssignment.id)
            .filter(
                ManagerMRAssignment.manager_id == current_user.id,
                ManagerMRAssignment.mr_id == owner_id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
            )
            .first()
            is not None
        )
    return False


def visible_user_ids(db: Session, current_user: User) -> list[int] | None:
    """User ids whose records ``current_user`` may list: ``None`` = everyone (admin), else self (+ team for managers)."""
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return None
    if role == "MANAGER":
        team = [
            row[0]
            for row in db.query(ManagerMRAssignment.mr_id)
            .filter(
                ManagerMRAssignment.manager_id == current_user.id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
            )
            .all()
        ]
        return [current_user.id, *team]
    return [current_user.id]
