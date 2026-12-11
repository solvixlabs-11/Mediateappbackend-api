"""Admin endpoints for customer assignments (/customers/assignments)."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.customers.assignment_schemas import (
    AssignmentClose,
    AssignmentCreate,
    AssignmentResponse,
    AssignmentSummary,
    CustomerType,
    UnassignedCustomerItem,
)
from app.modules.customers.assignments import CustomerAssignmentService
from app.modules.users.models import User

router = APIRouter(prefix="/customers/assignments", tags=["Customer assignments"])


@router.get("", response_model=list[AssignmentResponse], summary="List customer assignments (Admin)")
def list_assignments(
    status_filter: Literal["active", "closed", "all"] = Query("active", alias="status"),
    employee_id: int | None = None,
    customer_type: CustomerType | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AssignmentResponse]:
    return CustomerAssignmentService(db).list(
        current_user, status_filter=status_filter, employee_id=employee_id, customer_type=customer_type, skip=skip, limit=limit
    )


@router.get("/unassigned", response_model=list[UnassignedCustomerItem], summary="Customers awaiting assignment (Admin review)")
def unassigned_customers(
    customer_type: CustomerType | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[UnassignedCustomerItem]:
    return CustomerAssignmentService(db).unassigned(current_user, customer_type=customer_type, skip=skip, limit=limit)


@router.get("/summary", response_model=AssignmentSummary, summary="Customers per MR / Manager (direct vs via MRs)")
def assignment_summary(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> AssignmentSummary:
    return CustomerAssignmentService(db).summary(current_user)


@router.get("/history", response_model=list[AssignmentResponse], summary="Complete assignment history of one customer")
def assignment_history(
    customer_type: CustomerType,
    customer_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AssignmentResponse]:
    return CustomerAssignmentService(db).history(current_user, customer_type, customer_id)


@router.post("", response_model=AssignmentResponse, status_code=status.HTTP_201_CREATED,
             summary="Assign or reassign a customer (Admin)")
def assign_customer(
    payload: AssignmentCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> AssignmentResponse:
    return CustomerAssignmentService(db).assign(payload, current_user)


@router.post("/{assignment_id}/close", response_model=AssignmentResponse, summary="Close an assignment (Admin)")
def close_assignment(
    assignment_id: int,
    payload: AssignmentClose | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AssignmentResponse:
    return CustomerAssignmentService(db).close(assignment_id, current_user, payload.notes if payload else None)
