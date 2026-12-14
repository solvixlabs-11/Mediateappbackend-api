"""Admin endpoints for employee area assignments. Writes are Admin only (default-deny RBAC + service check)."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.employee_areas.schemas import (
    AreaAssignmentClose,
    AreaAssignmentCreate,
    AreaAssignmentCreateResult,
    AreaAssignmentGap,
    AreaAssignmentResponse,
)
from app.modules.employee_areas.service import EmployeeAreaService
from app.modules.users.models import User

router = APIRouter(prefix="/employee-area-assignments", tags=["Employee area assignments"])


@router.get("", response_model=list[AreaAssignmentResponse], summary="List area assignments, current and history (Admin)")
def list_assignments(
    status_filter: Literal["active", "closed", "all"] = Query("active", alias="status"),
    employee_id: int | None = None,
    area_id: int | None = None,
    state_id: int | None = None,
    city_id: int | None = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AreaAssignmentResponse]:
    return EmployeeAreaService(db).list(
        current_user, status_filter=status_filter, employee_id=employee_id, area_id=area_id,
        state_id=state_id, city_id=city_id, skip=skip, limit=limit,
    )


@router.get("/gaps", response_model=list[AreaAssignmentGap], summary="MR/Manager employees with no area assigned (Admin)")
def assignment_gaps(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> list[AreaAssignmentGap]:
    service = EmployeeAreaService(db)
    return service.gaps(current_user)


@router.post(
    "",
    response_model=AreaAssignmentCreateResult,
    status_code=status.HTTP_201_CREATED,
    summary="Assign one or more areas to an MR or Manager (Admin)",
)
def assign_areas(
    payload: AreaAssignmentCreate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> AreaAssignmentCreateResult:
    return EmployeeAreaService(db).assign(payload, current_user)


@router.post("/{assignment_id}/unassign", response_model=AreaAssignmentResponse, summary="Close an area assignment (Admin)")
def unassign_area(
    assignment_id: int,
    payload: AreaAssignmentClose | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AreaAssignmentResponse:
    return EmployeeAreaService(db).unassign(assignment_id, current_user, payload.notes if payload else None)
