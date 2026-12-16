"""Unassigned_Customers_Division_Wise_Report."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.customers.models import Chemist, Doctor, Stockist
from app.modules.customers.scope import scope_filter, scope_for_user_ids
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn


class UnassignedCustomersDivisionReport(BaseReport):
    key = "unassigned_customers_division"
    title = "Unassigned_Customers_Division_Wise_Report"
    group = "Doctor & Customer"
    description = "Customers with no employee assigned, by division."
    landscape = False
    allowed_roles = ["ADMIN", "MANAGER"]

    footer = "Doctors, chemists and stockists you may see that have no territory. (Divisions are not used in this system.)"

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="customer_type", label="Customer Type", type="string", align="center"),
            ReportColumn(key="name", label="Customer Name", type="string"),
            ReportColumn(key="code", label="Code", type="string", align="center"),
            ReportColumn(key="status", label="Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        scope = scope_for_user_ids(db, user_ids)
        rows = []
        for ctype, model, name_attr in (("DOCTOR", Doctor, "full_name"), ("CHEMIST", Chemist, "shop_name"),
                                        ("STOCKIST", Stockist, "agency_name")):
            stmt = select(model).where(model.territory_id.is_(None), model.is_deleted == False)  # noqa: E712
            clause = scope_filter(model, scope)
            for c in db.execute(stmt if clause is None else stmt.where(clause)).scalars():
                rows.append({
                    "customer_type": ctype,
                    "name": getattr(c, name_attr),
                    "code": getattr(c, "code", None) or "-",
                    "status": "NO_TERRITORY",
                })
        return rows

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "total_unassigned_customers": len(items),
        }

ReportEngineRegistry.register(UnassignedCustomersDivisionReport)
