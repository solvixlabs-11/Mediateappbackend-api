"""Who may see and use which doctors, chemists, stockists and hospitals.

Strict creator-only rule:

* MR      - only the customers that MR created.
* Manager - customers created by themselves and by their *currently* assigned MRs.
* Admin   - everything.

Territory, area, team-mate or reporting-line membership never grants access to a customer another MR created.
``customers.territory_id`` is a descriptive field only; it is not part of any visibility decision.
A customer with no creator on record (older imported rows) is therefore visible to Admin only.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, false
from sqlalchemy.orm import Session

from app.core.visibility import visible_user_ids
from app.modules.users.models import User


@dataclass(frozen=True)
class CustomerScope:
    """Users whose own additions are visible. (No territory component: territory never grants access.)"""

    creator_ids: frozenset[int]


def scope_for_user_ids(db: Session, user_ids: Iterable[int] | None) -> CustomerScope | None:
    """Scope covering the customers created by the given users (``None`` = unrestricted, i.e. admin)."""
    if user_ids is None:
        return None
    return CustomerScope(frozenset(int(u) for u in user_ids))


def scope_for_user(db: Session, current_user: User) -> CustomerScope | None:
    """Admin: unrestricted. Manager: self + current team. MR: self only."""
    return scope_for_user_ids(db, visible_user_ids(db, current_user))


def scope_filter(model: Any, scope: CustomerScope | None) -> ColumnElement[bool] | None:
    """SQL condition limiting ``model`` (Doctor/Chemist/Stockist/Hospital) to ``scope``; ``None`` = no limit."""
    if scope is None:
        return None
    if not scope.creator_ids:
        return false()
    return model.created_by.in_(scope.creator_ids)


def in_scope(customer: Any, scope: CustomerScope | None) -> bool:
    """Same rule as ``scope_filter`` for a single loaded customer."""
    if scope is None:
        return True
    return customer.created_by is not None and customer.created_by in scope.creator_ids
