"""Unassigned_MR_Customer_Wise_Report."""

from datetime import datetime
from typing import Any

from sqlalchemy import select, true
from sqlalchemy.orm import Session

from app.modules.customers.models import CustomerAssignment
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.reports.utils import designations_for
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
        # MRs with no active customer assignment (customer_assignments is the source of truth, not territories).
        assigned = select(CustomerAssignment.employee_id).where(CustomerAssignment.is_active == true())
        users_q = (
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(Role.code == "MR", User.is_active == true(), User.is_deleted == False, User.id.not_in(assigned))  # noqa: E712
        )
        if user_ids is not None:  # [] means "no visible users", not "everyone"
            users_q = users_q.where(User.id.in_(user_ids or [0]))
        users = db.execute(users_q.order_by(User.full_name)).scalars().all()
        desig = designations_for(db, [u.id for u in users])
        rows = []
        for u in users:
            rows.append({
                "employee": u.full_name,
                "emp_code": u.registration_code or u.employee_code,
                "designation": desig.get(u.id) or "MR",
                "status": "NO_CUSTOMERS",
            })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "unassigned_reps_count": len(items),
        }

ReportEngineRegistry.register(UnassignedMrCustomerReport)
