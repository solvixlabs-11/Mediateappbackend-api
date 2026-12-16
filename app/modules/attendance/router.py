"""Attendance REST API endpoints."""

from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.attendance.schemas import (
    AttendanceCheckInRequest,
    AttendanceCheckOutRequest,
    AttendanceResponse,
)
from app.modules.attendance.service import AttendanceService
from app.modules.hierarchy.service import require_territory_assignment
from app.modules.users.models import User

router = APIRouter(prefix="/attendance", tags=["Attendance"])


@router.get(
    "/today",
    response_model=AttendanceResponse | None,
    summary="Get today's attendance status for logged-in user",
)
def get_today_attendance(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AttendanceResponse | None:
    """Check if MR has checked in or checked out today."""
    service = AttendanceService(db)
    return service.get_today_attendance(current_user)


@router.post(
    "/check-in",
    dependencies=[Depends(require_territory_assignment)],
    response_model=AttendanceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record daily morning check-in",
)
def check_in(
    payload: AttendanceCheckInRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AttendanceResponse:
    """Record user check-in with GPS coordinates."""
    service = AttendanceService(db)
    return service.check_in(payload, current_user)


@router.post(
    "/check-out",
    dependencies=[Depends(require_territory_assignment)],
    response_model=AttendanceResponse,
    summary="Record daily evening check-out",
)
def check_out(
    payload: AttendanceCheckOutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AttendanceResponse:
    """Record user check-out."""
    service = AttendanceService(db)
    return service.check_out(payload, current_user)


@router.get(
    "/pending-punch-out",
    response_model=AttendanceResponse | None,
    summary="A previous day's attendance that still needs a punch-out",
)
def get_pending_punch_out(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AttendanceResponse | None:
    """The app shows a popup asking to punch out for that day before today's punch-in."""
    return AttendanceService(db).get_pending_punch_out(current_user)


@router.post(
    "/pending-punch-out",
    dependencies=[Depends(require_territory_assignment)],
    response_model=AttendanceResponse,
    summary="Punch out now for a previous day that was left open",
)
def punch_out_previous_day(
    payload: AttendanceCheckOutRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AttendanceResponse:
    """Records the punch-out at the current time on the forgotten day, marked as a late punch-out."""
    return AttendanceService(db).punch_out_previous_day(payload, current_user)


@router.get(
    "/history",
    response_model=list[AttendanceResponse],
    summary="Get user attendance history",
)
def get_attendance_history(
    user_id: int | None = Query(default=None, description="Filter by user ID (Admin/Manager only)"),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AttendanceResponse]:
    """Fetch attendance history for date range."""
    service = AttendanceService(db)
    return service.list_history(
        current_user=current_user,
        user_id=user_id,
        start_date=start_date,
        end_date=end_date,
        skip=skip,
        limit=limit,
    )
