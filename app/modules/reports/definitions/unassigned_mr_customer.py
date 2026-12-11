"""Unassigned_MR_Customer_Wise_Report."""

from datetime import datetime
from typing import Any

from sqlalchemy import select, true
from sqlalchemy.orm import Session

from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.territories.models import UserTerritoryAssignment
from app.modules.users.models import Role, User


class UnassignedMrCustomerReport(BaseReport):
    key = "unassigned_mr_customer"
    title = "Unassigned_MR_Customer_Wise_Report"
    group = "Doctor & Customer"
    description = "Employees with no customers assigned."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER"]

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="employee", label="Employee", type="string"),
            ReportColumn(key="emp_code", label="Emp Code", type="string", align="center"),
            ReportColumn(key="designation", label="Designation", type="string"),
            ReportColumn(key="status", label="Mapping Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        # MRs (role code) with no active territory assignment; User has no territory_id column.
        assigned = select(UserTerritoryAssignment.user_id).where(
            UserTerritoryAssignment.unassigned_at.is_(None)
        )
        users_q = (
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(Role.code == "MR", User.is_active == true(), User.id.not_in(assigned))
        )
        if user_ids is not None:  # [] means "no visible users", not "everyone"
            users_q = users_q.where(User.id.in_(user_ids))
        users = db.execute(users_q).scalars().all()
        rows = []
        for u in users:
            rows.append({
                "employee": u.full_name,
                "emp_code": u.employee_code,
                "designation": getattr(u, "designation", "MR") or "MR",
                "status": "NO_CUSTOMERS",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "unassigned_reps_count": len(items),
        }

ReportEngineRegistry.register(UnassignedMrCustomerReport)
