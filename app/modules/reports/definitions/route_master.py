"""MR Wise Route Master: each employee's working areas, Manager and assigned customers.

Hierarchy and areas come only from the current sources of truth:
* working areas: active ``employee_area_assignments`` (Admin controlled, used by the Monthly Tour Plan);
* Manager: the open Manager-MR link (``manager_mr_assignments``);
* customers: active ``customer_assignments``.
The old territory tables (``territories`` / ``user_territory_assignments``) are no longer read here.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.modules.customers.models import CustomerAssignment
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.masters.models import Area, City
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.users.models import ManagerMRAssignment, Role, User

FIELD_ROLES = ("MR", "MANAGER")


class RouteMasterReport(BaseReport):
    key = "route_master"
    title = "MR Wise Route Master"
    group = "Doctor & Customer"
    description = "Assigned working areas, Manager and assigned customers per employee."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Reg. Code", type="string", align="center"),
            ReportColumn(key="designation", label="Role", type="string", align="center"),
            ReportColumn(key="manager", label="Manager", type="string"),
            ReportColumn(key="territory", label="Assigned Areas", type="string"),
            ReportColumn(key="cities", label="Cities", type="string"),
            ReportColumn(key="areas", label="Areas", type="number", align="right"),
            ReportColumn(key="doctors", label="Assigned Doctors", type="number", align="right"),
            ReportColumn(key="chemists", label="Assigned Chemists", type="number", align="right"),
            ReportColumn(key="stockists", label="Assigned Stockists", type="number", align="right"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None,
                  end_utc: datetime | None) -> list[dict[str, Any]]:
        users_q = (
            db.query(User).join(Role, Role.id == User.role_id)
            .filter(User.is_active == True, User.is_deleted == False, Role.code.in_(FIELD_ROLES))  # noqa: E712
        )
        if user_ids is not None:  # [] means "no visible users", not "everyone"
            users_q = users_q.filter(User.id.in_(user_ids or [0]))
        users = users_q.order_by(User.full_name.asc()).all()
        ids = [u.id for u in users] or [0]

        areas: dict[int, list[tuple[str, str]]] = defaultdict(list)
        for emp_id, area, city in (
            db.query(EmployeeAreaAssignment.employee_id, Area.name, City.name)
            .join(Area, Area.id == EmployeeAreaAssignment.area_id)
            .join(City, City.id == Area.city_id)
            .filter(EmployeeAreaAssignment.employee_id.in_(ids), EmployeeAreaAssignment.is_active == True)  # noqa: E712
            .order_by(City.name.asc(), Area.name.asc())
        ):
            areas[emp_id].append((area, city))

        managers = dict(
            db.query(ManagerMRAssignment.mr_id, User.full_name)
            .join(User, User.id == ManagerMRAssignment.manager_id)
            .filter(
                ManagerMRAssignment.mr_id.in_(ids),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        )

        customers: dict[tuple[int, str], int] = {
            (emp, ctype): int(n)
            for emp, ctype, n in db.query(
                CustomerAssignment.employee_id, CustomerAssignment.customer_type, func.count(CustomerAssignment.id)
            )
            .filter(CustomerAssignment.employee_id.in_(ids), CustomerAssignment.is_active == True)  # noqa: E712
            .group_by(CustomerAssignment.employee_id, CustomerAssignment.customer_type)
        }

        rows = []
        for u in users:
            mine = areas.get(u.id, [])
            role = u.role.code if u.role else ""
            rows.append({
                "employee": u.full_name,
                "emp_code": u.registration_code or u.employee_code,
                "designation": role,
                "manager": managers.get(u.id, "-") if role == "MR" else "Admin",
                "territory": ", ".join(a for a, _ in mine) or "Not assigned",
                "cities": ", ".join(dict.fromkeys(c for _, c in mine)),
                "areas": len(mine),
                "doctors": customers.get((u.id, "DOCTOR"), 0),
                "chemists": customers.get((u.id, "CHEMIST"), 0),
                "stockists": customers.get((u.id, "STOCKIST"), 0),
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_assigned_reps": len(items),
            "without_areas": sum(1 for i in items if not i.get("areas")),
            "total_mapped_doctors": sum(int(i.get("doctors", 0)) for i in items),
            "total_mapped_chemists": sum(int(i.get("chemists", 0)) for i in items),
        }


ReportEngineRegistry.register(RouteMasterReport)
