"""Who may read whose operational records (visits, attendance) - shared by list endpoints.

Two different "teams" exist and must not be mixed up:

* **direct team** (``active_team_mr_ids`` / ``is_active_team_member``): the people who report straight to a
  Manager. Every *decision* (approve/reject, tour-plan review, task assignment, deviations) uses this set only.
* **whole team** (``team_subtree_ids`` / ``is_in_team_subtree``): everyone below a Manager through any number of
  reporting levels (ZBH -> RBH -> ARBH -> BH). *Viewing* records (lists, reports, dashboards, tracking) uses this.
"""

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


def team_subtree_ids(db: Session, manager_id: int) -> list[int]:
    """Everyone below ``manager_id`` through open reporting links, at any depth (never the manager themselves).

    Walks the links one level per query (the chart is a few levels deep). Safe against bad data: a loop in the
    links stops the walk instead of running forever.
    """
    seen: set[int] = set()
    order: list[int] = []
    frontier = [manager_id]
    while frontier:
        rows = (
            db.query(ManagerMRAssignment.mr_id)
            .filter(
                ManagerMRAssignment.manager_id.in_(frontier),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        )
        frontier = []
        for (member,) in rows:
            if member != manager_id and member not in seen:
                seen.add(member)
                order.append(member)
                frontier.append(member)
    return order


def manager_chain_ids(db: Session, user_id: int) -> list[int]:
    """Every Manager above ``user_id`` through open reporting links, nearest first (never the user themselves).

    The exact reverse of ``team_subtree_ids``: X is in this list when ``user_id`` is in X's subtree. It only walks
    upwards, so it can never reach a colleague or another team. Inactive Managers are included, which keeps the
    levels above them reachable; the caller drops inactive people. A loop in bad data stops the walk.
    """
    seen: set[int] = {user_id}
    order: list[int] = []
    frontier = [user_id]
    while frontier:
        rows = (
            db.query(ManagerMRAssignment.manager_id)
            .filter(
                ManagerMRAssignment.mr_id.in_(frontier),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        )
        frontier = [m for m in dict.fromkeys(r[0] for r in rows) if m not in seen]
        seen.update(frontier)
        order += frontier
    return order


def is_in_team_subtree(db: Session, manager_id: int, user_id: int) -> bool:
    """True when ``user_id`` sits anywhere below ``manager_id`` (same rule as ``team_subtree_ids``)."""
    return user_id in set(team_subtree_ids(db, manager_id))


def can_decide_for_user(db: Session, current_user: User, owner_id: int | None) -> bool:
    """True when ``current_user`` may approve/reject ``owner_id``'s record: Admin, or the owner's DIRECT Manager."""
    if owner_id is None:
        return False
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return True
    if role == "MANAGER":
        return is_active_team_member(db, current_user.id, owner_id)
    return False


def resolve_record_scope(
    db: Session,
    current_user: User,
    requested_user_id: int | None,
) -> tuple[int | None, list[int] | None]:
    """Return ``(single_user_id, allowed_user_ids)`` filters for a list query.

    * ADMIN: any requested user, or everyone.
    * MANAGER: themselves and their whole team (every level below them). Asking for someone else is 403; with
      no request the list is limited to that set.
    * everyone else (MR): always their own records, whatever was requested.
    """
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return requested_user_id, None
    if role == "MANAGER":
        team = team_subtree_ids(db, current_user.id)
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
    """True when ``current_user`` may see records owned by ``owner_id`` (self, whole team below them, or admin).

    Viewing only: use ``can_decide_for_user`` for approve/reject decisions.
    """
    if owner_id is None:
        return False
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES or owner_id == current_user.id:
        return True
    if role == "MANAGER":
        return is_in_team_subtree(db, current_user.id, owner_id)
    return False


def visible_user_ids(db: Session, current_user: User) -> list[int] | None:
    """User ids whose records ``current_user`` may list: ``None`` = everyone (admin), else self (+ whole team for managers)."""
    role = current_user.role.code if current_user.role else ""
    if role in ADMIN_CODES:
        return None
    if role == "MANAGER":
        team = team_subtree_ids(db, current_user.id)
        return [current_user.id, *team]
    return [current_user.id]
