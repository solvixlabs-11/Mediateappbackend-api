"""Shared pieces of the seven ERP-layout reports (attendance, punching, calls, doctor monthly, route master,
doctor type wise, tour plan).

Read-only. Every helper narrows inside the caller's scope (``user_ids`` from ``engine/scope.py``): a filter can
only make the set of people smaller, never larger.

Sources of truth:
* territory (HQ) of an employee: the active ``employee_territory_mappings`` row -> ``territory_masters``;
* designation: the same mapping -> ``designations``;
* Manager -> MR: open ``manager_mr_assignments`` rows;
* listed customer: a ``customer_assignments`` row of the visiting employee that was active at the call time
  (owner decision 2026-12-18); every other visited doctor / chemist is non-listed (NDV / NCV).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import CustomerAssignment
from app.modules.dcr.counting import EXCLUDED_VISIT_STATUSES
from app.modules.dcr.models import DcrVisit
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import TerritoryMaster
from app.modules.reports.utils import IST, id_values
from app.modules.users.models import ManagerMRAssignment, Role, User

FIELD_ROLES = ("MR", "MANAGER")
VISIT_RULE = "Visits counted: not deleted, and not rejected or draft."
LISTED_RULE = (
    "Listed = the customer was assigned to that employee (Customer Assignment) at the call time; "
    "other visited customers are non-listed."
)

STATUS_FILTER = {"name": "filter", "label": "Employee Status", "type": "select",
                 "options": ["ACTIVE", "INACTIVE", "ALL"], "default": "ACTIVE"}
EMPLOYEES_FILTER = {"name": "employees", "label": "Employees", "type": "multi_select", "source": "employees",
                    "helper_text": "Leave empty for everyone in your scope"}
MANAGERS_FILTER = {"name": "managers", "label": "Manager (team)", "type": "multi_select", "source": "managers",
                   "helper_text": "The selected Managers and their assigned MRs"}
HQ_FILTER = {"name": "hq_territories", "label": "Territory (HQ)", "type": "multi_select",
             "source": "territory_masters"}
DATE_RANGE_FILTER = {"name": "date_range", "label": "Date Range", "type": "date_range", "required": True}
MONTH_FILTER = {"name": "month", "label": "Month", "type": "month", "required": True}
YEAR_FILTER = {"name": "year", "label": "Year", "type": "year", "required": True}
PEOPLE_FILTERS = [EMPLOYEES_FILTER, MANAGERS_FILTER, HQ_FILTER, STATUS_FILTER]
PEOPLE_FILTER_NAMES = frozenset({"employees", "managers", "hq_territories", "filter"})


# ------------------------------------------------------------------------------------------- formatting
def naive_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


def ist(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return aware.astimezone(IST)


def fmt_date(d: date | None) -> str:
    return d.strftime("%d-%m-%Y") if d else ""


def fmt_dt(dt: datetime | None) -> str:
    """DD-MM-YYYY HH:MM AM/PM in IST (the reference format)."""
    local = ist(dt)
    return local.strftime("%d-%m-%Y %I:%M %p") if local else ""


def fmt_duration(start: datetime | None, end: datetime | None) -> str:
    """Elapsed H:MM:SS; hours may exceed 24 when the punch-out was made days later."""
    a, b = naive_utc(start), naive_utc(end)
    if not a or not b or b < a:
        return ""
    secs = int((b - a).total_seconds())
    return f"{secs // 3600}:{secs % 3600 // 60:02d}:{secs % 60:02d}"


def now_ist_text() -> str:
    return datetime.now(IST).strftime("%d-%m-%Y %H:%M:%S")


def days_between(first: date, last: date) -> list[date]:
    return [first + timedelta(days=i) for i in range((last - first).days + 1)] if last >= first else []


# ------------------------------------------------------------------------------------------- people
def managers_team(db: Session, manager_ids: list[int]) -> set[int]:
    """The Managers themselves plus their currently assigned MRs."""
    if not manager_ids:
        return set()
    rows = db.execute(
        select(ManagerMRAssignment.mr_id).where(
            ManagerMRAssignment.manager_id.in_(manager_ids),
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.is_deleted == False,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
    ).scalars()
    return set(manager_ids) | {int(r) for r in rows}


def employees_in_territories(db: Session, territory_ids: list[int]) -> set[int]:
    if not territory_ids:
        return set()
    return {
        int(r) for r in db.execute(
            select(EmployeeTerritoryMapping.employee_id).where(
                EmployeeTerritoryMapping.territory_id.in_(territory_ids),
                EmployeeTerritoryMapping.is_active == True,  # noqa: E712
                EmployeeTerritoryMapping.unassigned_at.is_(None),
            )
        ).scalars()
    }


def report_people(db: Session, filters: dict[str, Any], user_ids: list[int] | None,
                  roles: tuple[str, ...] = FIELD_ROLES) -> list[User]:
    """MRs / Managers in scope, narrowed by the employees, managers, HQ territory and status filters."""
    q = select(User).join(Role, Role.id == User.role_id).where(
        Role.code.in_(roles), User.is_deleted == False  # noqa: E712
    )
    status = str(filters.get("filter") or "ACTIVE").upper()
    if status == "ACTIVE":
        q = q.where(User.is_active == True)  # noqa: E712
    elif status == "INACTIVE":
        q = q.where(User.is_active == False)  # noqa: E712
    if user_ids is not None:
        q = q.where(User.id.in_(user_ids or [0]))
    wanted = id_values(filters.get("employees"))
    if wanted:
        q = q.where(User.id.in_(wanted))
    managers = id_values(filters.get("managers"))
    if managers:
        q = q.where(User.id.in_(managers_team(db, managers) or {0}))
    territories = id_values(filters.get("hq_territories"))
    if territories:
        q = q.where(User.id.in_(employees_in_territories(db, territories) or {0}))
    return list(db.execute(q.order_by(User.full_name)).scalars().unique().all())


def territories_of(db: Session, ids: list[int] | set[int]) -> dict[int, tuple[str, str]]:
    """Employee -> (territory name, territory code) of the active territory mapping (latest wins)."""
    rows = db.execute(
        select(EmployeeTerritoryMapping.employee_id, TerritoryMaster.name, TerritoryMaster.code)
        .join(TerritoryMaster, TerritoryMaster.id == EmployeeTerritoryMapping.territory_id)
        .where(
            EmployeeTerritoryMapping.employee_id.in_(list(ids) or [0]),
            EmployeeTerritoryMapping.is_active == True,  # noqa: E712
            EmployeeTerritoryMapping.unassigned_at.is_(None),
        )
        .order_by(EmployeeTerritoryMapping.assigned_at.asc(), EmployeeTerritoryMapping.id.asc())
    ).all()
    return {int(emp): ((name or "").strip(), (code or "").strip()) for emp, name, code in rows}


def emp_label(name: str, terr: tuple[str, str] | None) -> str:
    """NAME(TERRITORY - CODE) as the reference prints employees."""
    return f"{name}({terr[0]} - {terr[1]})" if terr and terr[0] else name


def employees_label(db: Session, filters: dict[str, Any], people: list[User]) -> str:
    """ALL when no employee was picked, else the picked people as NAME(TERRITORY - CODE)."""
    if not id_values(filters.get("employees")):
        return "ALL"
    terr = territories_of(db, [u.id for u in people])
    return ",".join(emp_label(u.full_name, terr.get(u.id)) for u in people) or "ALL"


def user_detail(db: Session, user_id: int | None) -> str:
    u = db.get(User, user_id) if user_id else None
    return u.full_name if u else ""


# ------------------------------------------------------------------------------------------- visits
def counted_visits(db: Session, ids: list[int], first: date, last: date) -> list[DcrVisit]:
    return list(
        db.execute(
            select(DcrVisit).where(
                DcrVisit.user_id.in_(ids or [0]), DcrVisit.dcr_date >= first, DcrVisit.dcr_date <= last,
                DcrVisit.deleted_at.is_(None), DcrVisit.status.notin_(EXCLUDED_VISIT_STATUSES),
            ).order_by(DcrVisit.call_time.asc(), DcrVisit.id.asc())
        ).scalars().all()
    )


_ASSIGN_COLUMN = {"DOCTOR": "doctor_id", "CHEMIST": "chemist_id", "STOCKIST": "stockist_id"}


class ListedIndex:
    """Answers 'was this customer assigned to this employee at this moment?' from customer_assignments history."""

    def __init__(self, db: Session, visits: list[DcrVisit]) -> None:
        self._spans: dict[tuple[str, int], list[tuple[int, datetime, datetime | None]]] = defaultdict(list)
        wanted: dict[str, set[int]] = defaultdict(set)
        for v in visits:
            col = _ASSIGN_COLUMN.get(v.customer_type)
            cid = getattr(v, col) if col else None
            if cid:
                wanted[v.customer_type].add(int(cid))
        for ctype, ids in wanted.items():
            col = getattr(CustomerAssignment, _ASSIGN_COLUMN[ctype])
            for a in db.execute(
                select(CustomerAssignment).where(CustomerAssignment.customer_type == ctype, col.in_(ids))
            ).scalars():
                self._spans[(ctype, int(getattr(a, _ASSIGN_COLUMN[ctype])))].append(
                    (int(a.employee_id), naive_utc(a.assigned_at), naive_utc(a.unassigned_at))
                )

    def listed(self, v: DcrVisit) -> bool:
        col = _ASSIGN_COLUMN.get(v.customer_type)
        cid = getattr(v, col) if col else None
        if not cid:
            return False
        at = naive_utc(v.call_time) or datetime.max
        return any(
            emp == v.user_id and start <= at and (end is None or at < end)
            for emp, start, end in self._spans.get((v.customer_type, int(cid)), [])
        )


def period_label(first: date | None, last: date | None) -> tuple[str, str]:
    return fmt_date(first), fmt_date(last)


def selection_label(db: Session, filters: dict[str, Any], people: list[User]) -> str:
    """The EMP. NAMES parameter: ALL, or the picked employees, plus any Manager / HQ narrowing."""
    parts = [employees_label(db, filters, people)]
    managers = id_values(filters.get("managers"))
    if managers:
        names = db.execute(select(User.full_name).where(User.id.in_(managers))).scalars().all()
        parts.append("Team of " + ", ".join(names))
    territories = id_values(filters.get("hq_territories"))
    if territories:
        rows = db.execute(select(TerritoryMaster.name, TerritoryMaster.code)
                          .where(TerritoryMaster.id.in_(territories))).all()
        parts.append("HQ " + ", ".join(f"{n} - {c}" for n, c in rows))
    return "; ".join(parts)
