"""Who may see and use which doctors, chemists, stockists and hospitals.

Three modes, selected by ``CUSTOMER_ACCESS_MODE`` (default ``both``):

* ``both``       - the union of the two rules below: a user sees the customers they created AND the customers
                   assigned to them on the web, whoever created those. Admin sees everything.
* ``creator``    - the customers a user created (the rule in force before assignments existed).
* ``assignment`` - the customers *actively assigned* in ``customer_assignments``:
    MR       - customers assigned to that MR.
    Manager  - customers assigned to the Manager + customers assigned to their *currently* assigned MRs.
               (A customer assigned to a Manager is never visible to that Manager's MRs.)
    Admin    - everything.

The user set that is allowed to *own* customers is the same in both modes (``visible_user_ids``). Territory, area,
team-mates and reporting lines never grant access to a customer owned by someone else. Hospitals have no
assignment table and always follow the creator rule. A doctor/chemist/stockist with no owner is Admin-only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, false, or_, select, true
from sqlalchemy.orm import Session, object_session

from app.core.config import get_settings
from app.core.visibility import visible_user_ids
from app.modules.customers.models import CustomerAssignment
from app.modules.users.models import User

# model table name -> (customer_type, FK column on customer_assignments)
_ASSIGNABLE = {
    "doctors": ("DOCTOR", "doctor_id"),
    "chemists": ("CHEMIST", "chemist_id"),
    "stockists": ("STOCKIST", "stockist_id"),
}


def access_mode() -> str:
    """``both``, ``creator`` or ``assignment`` (kept as a function so tests can switch it)."""
    return get_settings().CUSTOMER_ACCESS_MODE


@dataclass(frozen=True)
class CustomerScope:
    """Users whose customers are visible (creators in ``creator`` mode, assignees in ``assignment`` mode)."""

    creator_ids: frozenset[int]


def scope_for_user_ids(db: Session, user_ids: Iterable[int] | None) -> CustomerScope | None:
    """Scope covering the customers owned by the given users (``None`` = unrestricted, i.e. admin)."""
    if user_ids is None:
        return None
    return CustomerScope(frozenset(int(u) for u in user_ids))


def scope_for_user(db: Session, current_user: User) -> CustomerScope | None:
    """Admin: unrestricted. Manager: self + current team. MR: self only."""
    return scope_for_user_ids(db, visible_user_ids(db, current_user))


def _assignment_column(model: Any) -> tuple[str, Any] | None:
    name = getattr(model, "__tablename__", None)
    if name in _ASSIGNABLE and access_mode() in ("assignment", "both"):
        ctype, col = _ASSIGNABLE[name]
        return ctype, getattr(CustomerAssignment, col)
    return None


def scope_filter(model: Any, scope: CustomerScope | None) -> ColumnElement[bool] | None:
    """SQL condition limiting ``model`` (Doctor/Chemist/Stockist/Hospital) to ``scope``; ``None`` = no limit."""
    if scope is None:
        return None
    if not scope.creator_ids:
        return false()
    assigned = _assignment_column(model)
    if assigned is None:
        return model.created_by.in_(scope.creator_ids)
    _, column = assigned
    by_assignment = model.id.in_(
        select(column).where(
            column.isnot(None),
            CustomerAssignment.is_active == true(),
            CustomerAssignment.employee_id.in_(scope.creator_ids),
        )
    )
    if access_mode() == "both":
        return or_(model.created_by.in_(scope.creator_ids), by_assignment)
    return by_assignment


def in_scope(customer: Any, scope: CustomerScope | None) -> bool:
    """Same rule as ``scope_filter`` for a single loaded customer."""
    if scope is None:
        return True
    assigned = _assignment_column(type(customer))
    if assigned is None:
        return customer.created_by is not None and customer.created_by in scope.creator_ids
    _, column = assigned
    if access_mode() == "both" and customer.created_by is not None and customer.created_by in scope.creator_ids:
        return True
    db = object_session(customer)
    if db is None or not scope.creator_ids:
        return False
    hit = db.execute(
        select(CustomerAssignment.id).where(
            column == customer.id,
            CustomerAssignment.is_active == true(),
            CustomerAssignment.employee_id.in_(scope.creator_ids),
        )
    ).first()
    return hit is not None


def owned_pairs(db: Session, model: Any, user_ids: Iterable[int]) -> list[tuple[int, int]]:
    """``(customer_id, owner_id)`` for the live customers owned by ``user_ids`` (mode aware, non-deleted, active)."""
    ids = [int(u) for u in user_ids]
    if not ids:
        return []
    assigned = _assignment_column(model)
    if assigned is None:
        return [
            (r[0], r[1])
            for r in db.query(model.id, model.created_by).filter(
                model.created_by.in_(ids), model.is_active == true(), model.is_deleted == false()
            )
        ]
    _, column = assigned
    pairs = [
        (r[0], r[1])
        for r in db.query(column, CustomerAssignment.employee_id)
        .join(model, model.id == column)
        .filter(
            CustomerAssignment.is_active == true(),
            CustomerAssignment.employee_id.in_(ids),
            model.is_active == true(),
            model.is_deleted == false(),
        )
    ]
    if access_mode() == "both":
        created = db.query(model.id, model.created_by).filter(
            model.created_by.in_(ids), model.is_active == true(), model.is_deleted == false()
        )
        seen = set(pairs)
        pairs += [(r[0], r[1]) for r in created if (r[0], r[1]) not in seen]
    return pairs
