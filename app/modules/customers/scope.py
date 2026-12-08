"""Who may see which doctors, chemists, stockists and hospitals.

A customer is visible to a user when it belongs to one of the user's assigned territories, or when the user
added it themselves. Managers get the same rule over themselves plus their active team; Admin sees everything.
A user with no territory therefore sees only the customers they added (never the whole company).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, false, or_
from sqlalchemy.orm import Session

from app.core.visibility import visible_user_ids
from app.modules.territories.models import Territory, UserTerritoryAssignment
from app.modules.users.models import User


@dataclass(frozen=True)
class CustomerScope:
    """Territories whose customers are visible, and users whose own additions are visible."""

    territory_ids: frozenset[int]
    creator_ids: frozenset[int]


def scope_for_user_ids(db: Session, user_ids: Iterable[int] | None) -> CustomerScope | None:
    """Scope covering the given users (``None`` = unrestricted, i.e. admin)."""
    if user_ids is None:
        return None
    ids = sorted({int(u) for u in user_ids})
    if not ids:
        return CustomerScope(frozenset(), frozenset())
    rows = (
        db.query(UserTerritoryAssignment.territory_id)
        .join(Territory, Territory.id == UserTerritoryAssignment.territory_id)
        .filter(
            UserTerritoryAssignment.user_id.in_(ids),
            UserTerritoryAssignment.unassigned_at.is_(None),
            UserTerritoryAssignment.is_deleted == False,  # noqa: E712
            Territory.is_active == True,  # noqa: E712
        )
        .all()
    )
    return CustomerScope(frozenset(int(r[0]) for r in rows), frozenset(ids))


def scope_for_user(db: Session, current_user: User) -> CustomerScope | None:
    """Admin: unrestricted. Manager: self + active team. MR: self only."""
    return scope_for_user_ids(db, visible_user_ids(db, current_user))


def scope_filter(model: Any, scope: CustomerScope | None) -> ColumnElement[bool] | None:
    """SQL condition limiting ``model`` (Doctor/Chemist/Stockist/Hospital) to ``scope``; ``None`` = no limit."""
    if scope is None:
        return None
    conditions = []
    if scope.territory_ids:
        conditions.append(model.territory_id.in_(scope.territory_ids))
    if scope.creator_ids:
        conditions.append(model.created_by.in_(scope.creator_ids))
    return or_(*conditions) if conditions else false()


def in_scope(customer: Any, scope: CustomerScope | None) -> bool:
    """Same rule as ``scope_filter`` for a single loaded customer."""
    if scope is None:
        return True
    return customer.territory_id in scope.territory_ids or customer.created_by in scope.creator_ids
