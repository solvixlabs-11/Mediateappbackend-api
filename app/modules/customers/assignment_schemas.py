"""Request/response models for customer assignments."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

CustomerType = Literal["DOCTOR", "CHEMIST", "STOCKIST"]


class AssignmentCreate(BaseModel):
    """Assign (or reassign) one customer to one MR/Manager."""

    customer_type: CustomerType
    customer_id: int = Field(gt=0)
    employee_id: int = Field(gt=0)
    notes: str | None = Field(default=None, max_length=500)


class AssignmentClose(BaseModel):
    """Optional reason when closing an assignment."""

    notes: str | None = Field(default=None, max_length=500)


class AssignmentResponse(BaseModel):
    id: int
    customer_type: str
    customer_id: int
    customer_code: str | None = None
    customer_name: str | None = None
    employee_id: int
    employee_name: str | None = None
    employee_role: str | None = None
    assigned_by_id: int
    assigned_by_name: str | None = None
    assigned_at: datetime
    unassigned_at: datetime | None = None
    unassigned_by_id: int | None = None
    is_active: bool
    assignment_source: str
    notes: str | None = None


class UnassignedCustomerItem(BaseModel):
    """One row of the Admin review worklist."""

    customer_type: str
    customer_id: int
    customer_code: str | None = None
    customer_name: str
    customer_is_active: bool
    original_creator_id: int | None = None
    original_creator: str | None = None
    origin: str
    visit_count: int
    last_visit_date: date | None = None
    distinct_visitors: int


class EmployeeCustomerSummary(BaseModel):
    employee_id: int
    employee_name: str
    registration_code: str | None = None
    role: str
    total_doctors: int
    total_chemists: int
    total_stockists: int
    total_customers: int


class ManagerCustomerBreakdown(BaseModel):
    manager_id: int
    manager_name: str
    direct_doctors: int
    direct_chemists: int
    direct_stockists: int
    direct_total: int
    via_mr_doctors: int
    via_mr_chemists: int
    via_mr_stockists: int
    via_mr_total: int
    grand_total_distinct: int


class AssignmentSummary(BaseModel):
    employees: list[EmployeeCustomerSummary]
    managers: list[ManagerCustomerBreakdown]
    unassigned_total: int
