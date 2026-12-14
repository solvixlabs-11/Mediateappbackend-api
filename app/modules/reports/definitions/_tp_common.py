"""Shared helpers for the Tour Plan / field-activity reports (Planned vs Actual, Coverage, Field Force Health).

Everything here is read-only. A visit counts when it is not soft-deleted and was not rejected or left as a draft.
"""

from __future__ import annotations

import calendar
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from app.modules.reports.definitions.tour_plan_status import (
    PLAN_OWNER_ROLES,
    _id_list,
    resolve_plan_month,
)
from app.modules.users.models import ManagerMRAssignment, Role, User

COUNTED_VISIT_STATUSES_EXCLUDED = ("DRAFT", "REJECTED")
VISIT_RULE = "Visits counted: not deleted, and not rejected or draft."


def as_dict(filters: Any) -> dict[str, Any]:
    """The older /reports/{key} endpoint passes a Pydantic object; the schema-driven one passes a dict."""
    if isinstance(filters, dict):
        return filters
    return filters.model_dump() if hasattr(filters, "model_dump") else dict(vars(filters))


def month_bounds(filters: dict[str, Any]) -> tuple[date, date]:
    year, month = resolve_plan_month(filters)
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def employees_in_scope(db: Session, filters: dict[str, Any], user_ids: list[int] | None) -> list[User]:
    """MRs and Managers visible to the caller, optionally narrowed by the ``employees`` and ``filter`` fields."""
    q = (
        db.query(User).join(Role, Role.id == User.role_id)
        .filter(Role.code.in_(PLAN_OWNER_ROLES), User.is_deleted == False)  # noqa: E712
    )
    status = str(filters.get("filter") or "ACTIVE").upper()
    if status == "ACTIVE":
        q = q.filter(User.is_active == True)  # noqa: E712
    elif status == "INACTIVE":
        q = q.filter(User.is_active == False)  # noqa: E712
    if user_ids is not None:
        q = q.filter(User.id.in_(user_ids or [0]))
    wanted = [int(e) for e in _id_list(filters.get("employees")) if e.isdigit()]
    if wanted:
        q = q.filter(User.id.in_(wanted))
    return q.order_by(User.full_name.asc()).all()


def visits_in_range(db: Session, ids: list[int], start: date, end: date) -> list[DcrVisit]:
    return (
        db.query(DcrVisit)
        .filter(
            DcrVisit.user_id.in_(ids or [0]), DcrVisit.dcr_date >= start, DcrVisit.dcr_date <= end,
            DcrVisit.deleted_at.is_(None), DcrVisit.status.notin_(COUNTED_VISIT_STATUSES_EXCLUDED),
        )
        .all()
    )


def manager_names(db: Session, mr_ids: list[int]) -> dict[int, str]:
    rows = (
        db.query(ManagerMRAssignment.mr_id, User.full_name)
        .join(User, User.id == ManagerMRAssignment.manager_id)
        .filter(
            ManagerMRAssignment.mr_id.in_(mr_ids or [0]),
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.is_deleted == False,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .all()
    )
    return {int(mr): str(name) for mr, name in rows}


def pct(part: int, whole: int) -> str:
    return f"{round(part / whole * 100, 1) if whole else 0.0}%"


MONTH_FILTERS = [
    {"name": "month", "label": "Month", "type": "month", "required": True},
    {"name": "financial_year", "label": "Financial Year", "type": "financial_year", "required": True},
    {"name": "employees", "label": "Employees", "type": "multi_select", "source": "employees",
     "helper_text": "By default all are considered as selected"},
    {"name": "filter", "label": "Filter", "type": "select", "options": ["ALL", "ACTIVE", "INACTIVE"],
     "default": "ACTIVE"},
]
