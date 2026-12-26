"""Who receives a notification. Every rule lives here and is worked out on the server.

Two different sets of Managers are used, on purpose:
* **approval requests** go to the people who can decide them: the direct Manager(s) and the Admins;
* **customer events** go to the assignee's complete reporting chain (every level above them) and the Admins.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.visibility import ADMIN_CODES, manager_chain_ids, team_subtree_ids
from app.modules.users.models import ManagerMRAssignment, Role, User

_IN_CHUNK = 1000  # SQL Server allows at most 2,100 parameters per statement


def _active_users(db: Session):
    return db.query(User.id).filter(User.is_active == true(), User.is_deleted == False)  # noqa: E712


def active_only(db: Session, user_ids: Iterable[int | None]) -> list[int]:
    """The ids that belong to active, not deleted accounts: no duplicates, ascending.

    A fixed order matters: two requests adding rows for the same people then never wait for each other in a circle.
    """
    wanted = sorted({u for u in user_ids if u is not None})
    found: list[int] = []
    for i in range(0, len(wanted), _IN_CHUNK):
        found += [r[0] for r in _active_users(db).filter(User.id.in_(wanted[i : i + _IN_CHUNK])).all()]
    return sorted(found)


def admin_ids(db: Session) -> list[int]:
    return [r[0] for r in _active_users(db).join(Role, Role.id == User.role_id).filter(Role.code.in_(ADMIN_CODES)).all()]


def role_ids(db: Session, role_code: str) -> list[int]:
    codes = ADMIN_CODES if role_code == "ADMIN" else (role_code,)
    return [r[0] for r in _active_users(db).join(Role, Role.id == User.role_id).filter(Role.code.in_(codes)).all()]


def everyone_ids(db: Session) -> list[int]:
    return [r[0] for r in _active_users(db).all()]


def team_ids(db: Session, manager_id: int) -> list[int]:
    """Active people anywhere below the Manager (never the Manager themselves)."""
    return active_only(db, team_subtree_ids(db, manager_id))


def direct_manager_ids(db: Session, user_id: int) -> list[int]:
    return [
        r[0]
        for r in db.query(ManagerMRAssignment.manager_id)
        .filter(
            ManagerMRAssignment.mr_id == user_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.is_deleted == False,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .all()
    ]


def approver_ids(db: Session, requester_id: int) -> list[int]:
    """Who is asked to decide a request: the requester's direct Manager(s) and the Admins (who can decide anything)."""
    return [u for u in dict.fromkeys([*direct_manager_ids(db, requester_id), *admin_ids(db)]) if u != requester_id]


@dataclass
class CustomerAudience:
    """People to tell about a change of assignee. The groups never overlap, so nobody is told twice."""

    assignee: list[int] = field(default_factory=list)
    previous: list[int] = field(default_factory=list)
    managers: list[int] = field(default_factory=list)  # above the new assignee
    shared_managers: list[int] = field(default_factory=list)  # above both the new and the previous assignee
    previous_managers: list[int] = field(default_factory=list)  # above the previous assignee only
    admins: list[int] = field(default_factory=list)


def customer_audience(
    db: Session, *, assignee_id: int | None, previous_id: int | None, actor_id: int | None
) -> CustomerAudience:
    """Split the recipients of a customer event into groups; the person who did it is left out.

    Someone who fits several groups is placed in the first of: new assignee, previous assignee, Manager, Admin.
    """
    chain = manager_chain_ids(db, assignee_id) if assignee_id else []
    old_chain = manager_chain_ids(db, previous_id) if previous_id else []
    taken: set[int] = {actor_id} if actor_id else set()

    def take(ids: Iterable[int | None]) -> list[int]:
        out = [u for u in dict.fromkeys(ids) if u is not None and u not in taken]
        taken.update(out)
        return out

    return CustomerAudience(
        assignee=take([assignee_id]),
        previous=take([previous_id]),
        shared_managers=take(u for u in chain if u in old_chain),
        managers=take(chain),
        previous_managers=take(old_chain),
        admins=take(admin_ids(db)),
    )
