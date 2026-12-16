"""Territory Hierarchy Report: Admin -> Manager -> MR tree with each person's assigned working areas.

The hierarchy comes only from the open Manager-MR links (``manager_mr_assignments``) and the working areas from
active ``employee_area_assignments``. The old ``territories`` / ``user_territory_assignments`` are not read.
Filters: ``filter`` (ALL / ACTIVE / INACTIVE employees), ``employees``, ``states`` (by assigned area), ``designations``.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import Area, City, Designation, State
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.users.models import ManagerMRAssignment, Role, User


def _list(value: Any) -> list[str]:
    if value in (None, "", []):
        return []
    return [str(v).strip() for v in (value if isinstance(value, list) else [value]) if str(v).strip()]


class TerritoryHierarchyReport(BaseReport):
    key = "territory_hierarchy_report"
    extra_filters = frozenset({'designations', 'filter', 'states'})
    title = "Territory Hierarchy Report"
    group = "Doctor & Customer"
    description = "Manager and MR tree with each person's assigned working areas."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="manager", label="Manager", type="string"),
            ReportColumn(key="assigned_emp", label="Employee", type="string"),
            ReportColumn(key="code", label="Reg. Code", type="string", align="center"),
            ReportColumn(key="role", label="Role", type="string", align="center"),
            ReportColumn(key="designation", label="Designation", type="string"),
            ReportColumn(key="territory", label="Assigned Areas", type="string"),
            ReportColumn(key="cities", label="Cities", type="string"),
            ReportColumn(key="states", label="States", type="string"),
            ReportColumn(key="status", label="Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        filters = filters if isinstance(filters, dict) else {}
        q = db.query(User).join(Role, Role.id == User.role_id).filter(
            Role.code.in_(("MR", "MANAGER")), User.is_deleted == False  # noqa: E712
        )
        status = str(filters.get("filter") or "ALL").upper()
        if status == "ACTIVE":
            q = q.filter(User.is_active == True)  # noqa: E712
        elif status == "INACTIVE":
            q = q.filter(User.is_active == False)  # noqa: E712
        if user_ids is not None:
            q = q.filter(User.id.in_(user_ids or [0]))
        users = q.all()
        ids = [u.id for u in users] or [0]

        areas: dict[int, list[tuple[str, str, str, int]]] = defaultdict(list)
        for emp, area, city, state, state_id in (
            db.query(EmployeeAreaAssignment.employee_id, Area.name, City.name, State.name, State.id)
            .join(Area, Area.id == EmployeeAreaAssignment.area_id)
            .join(City, City.id == Area.city_id)
            .join(State, State.id == City.state_id)
            .filter(EmployeeAreaAssignment.employee_id.in_(ids), EmployeeAreaAssignment.is_active == True)  # noqa: E712
            .order_by(State.name, City.name, Area.name)
        ):
            areas[emp].append((area, city, state, state_id))

        manager_of = dict(
            db.query(ManagerMRAssignment.mr_id, ManagerMRAssignment.manager_id).filter(
                ManagerMRAssignment.mr_id.in_(ids),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
        )
        names = {u.id: u.full_name for u in db.query(User).filter(User.id.in_(set(manager_of.values()) | {0}))}
        designation = {
            emp: (code or "", name or "")
            for emp, code, name in db.query(
                EmployeeTerritoryMapping.employee_id, Designation.code, Designation.name
            )
            .join(Designation, Designation.id == EmployeeTerritoryMapping.designation_id)
            .filter(EmployeeTerritoryMapping.employee_id.in_(ids), EmployeeTerritoryMapping.is_active == True)  # noqa: E712
        }

        wanted_employees = {int(e) for e in _list(filters.get("employees")) if e.isdigit()}
        wanted_states = {int(s) for s in _list(filters.get("states")) if s.isdigit()}
        wanted_designations = {d.upper() for d in _list(filters.get("designations"))}

        rows = []
        for u in users:
            role = u.role.code if u.role else ""
            mine = areas.get(u.id, [])
            code, desig = designation.get(u.id, ("", ""))
            if wanted_employees and u.id not in wanted_employees:
                continue
            if wanted_states and not ({s for *_, s in mine} & wanted_states):
                continue
            if wanted_designations and not ({code.upper(), desig.upper()} & wanted_designations):
                continue
            manager = "Admin" if role == "MANAGER" else names.get(manager_of.get(u.id, 0), "No Manager")
            rows.append({
                "manager": manager,
                "assigned_emp": u.full_name,
                "code": u.registration_code or u.employee_code,
                "role": role,
                "designation": desig or role,
                "territory": ", ".join(a for a, *_ in mine) or "Unassigned",
                "cities": ", ".join(dict.fromkeys(c for _, c, *_ in mine)),
                "states": ", ".join(dict.fromkeys(s for _, _, s, _ in mine)),
                "status": "ACTIVE" if u.is_active else "INACTIVE",
            })
        # Managers first (under Admin), then each Manager's MRs grouped together
        rows.sort(key=lambda r: (r["role"] != "MANAGER", r["manager"], r["assigned_emp"]))
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "managers": sum(1 for i in items if i.get("role") == "MANAGER"),
            "mrs": sum(1 for i in items if i.get("role") == "MR"),
            "mrs_without_manager": sum(1 for i in items if i.get("manager") == "No Manager"),
            "without_areas": sum(1 for i in items if i.get("territory") == "Unassigned"),
        }


ReportEngineRegistry.register(TerritoryHierarchyReport)
