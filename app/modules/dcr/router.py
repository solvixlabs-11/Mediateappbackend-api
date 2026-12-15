"""DCR REST API endpoints."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.timezone import ist_today
from app.db.session import get_db
from app.modules.dcr.schemas import (
    DcrDailySummary,
    DcrVisitCreate,
    DcrVisitResponse,
    FollowUpCreate,
    FollowUpResponse,
    LastVisitResponse,
    PlannedVisitCreate,
    PlannedVisitResponse,
)
from app.modules.dcr.service import DcrService
from app.modules.hierarchy.service import require_territory_assignment
from app.modules.users.models import User

router = APIRouter(prefix="/dcr", tags=["Daily Call Report (DCR)"])


# 1. VISITS (Feature 7)
@router.post(
    "/visits",
    dependencies=[Depends(require_territory_assignment)],
    response_model=DcrVisitResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit DCR call with geofence verification",
)
def submit_dcr_visit(
    payload: DcrVisitCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DcrVisitResponse:
    """Submit doctor, chemist, hospital, or stockist call."""
    service = DcrService(db)
    return service.submit_dcr_visit(payload, current_user)


@router.post(
    "/visits/{visit_id}/photo",
    response_model=DcrVisitResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Attach the visit photo (JPEG) to my visit",
)
async def attach_visit_photo(
    visit_id: int,
    file: UploadFile = File(...),
    client_upload_uuid: str = Form(..., min_length=8, max_length=64),
    captured_at: datetime | None = Form(default=None),
    latitude: float | None = Form(default=None, ge=-90, le=90),
    longitude: float | None = Form(default=None, ge=-180, le=180),
    location_accuracy: float | None = Form(default=None, ge=0),
    address_text: str | None = Form(default=None, max_length=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DcrVisitResponse:
    """Owner only. The picture is stored through the Files storage; the visit response then carries ``photo``."""
    return await DcrService(db).attach_visit_photo(
        visit_id, file, current_user, client_upload_uuid=client_upload_uuid, captured_at=captured_at,
        latitude=latitude, longitude=longitude, location_accuracy=location_accuracy, address_text=address_text,
    )


@router.get(
    "/visits",
    response_model=list[DcrVisitResponse],
    summary="List DCR visits for current user or team",
)
def list_dcr_visits(
    user_id: int | None = Query(default=None, description="Filter by user ID (Admin/Manager only)"),
    dcr_date: date | None = Query(default=None),
    customer_type: str | None = Query(default=None),
    call_purpose: Literal["GROUP", "REGULAR", "REMINDER"] | None = Query(
        default=None, description="Filter by call purpose"
    ),
    doctor_id: int | None = Query(default=None, ge=1, description="Only visits to this doctor"),
    chemist_id: int | None = Query(default=None, ge=1, description="Only visits to this chemist"),
    stockist_id: int | None = Query(default=None, ge=1, description="Only visits to this stockist"),
    hospital_id: int | None = Query(default=None, ge=1, description="Only visits to this hospital"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DcrVisitResponse]:
    """Fetch DCR calls."""
    service = DcrService(db)
    return service.list_dcr_visits(
        current_user=current_user,
        user_id=user_id,
        dcr_date=dcr_date,
        customer_type=customer_type,
        skip=skip,
        limit=limit,
        call_purpose=call_purpose,
        doctor_id=doctor_id,
        chemist_id=chemist_id,
        stockist_id=stockist_id,
        hospital_id=hospital_id,
    )


@router.get(
    "/last-visit",
    response_model=LastVisitResponse,
    summary="Most recent submitted visit to one customer (within the caller's scope)",
)
def get_last_visit(
    customer_type: Literal["DOCTOR", "CHEMIST", "STOCKIST", "HOSPITAL"] = Query(...),
    customer_id: int = Query(..., ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LastVisitResponse:
    """Drives the "Last Visit Information" card on the visit form."""
    return DcrService(db).get_last_visit(current_user, customer_type, customer_id)


@router.get(
    "/visits/{visit_id}",
    response_model=DcrVisitResponse,
    summary="Get DCR visit details by ID",
)
def get_dcr_visit(
    visit_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DcrVisitResponse:
    """Fetch full DCR record with post-call analysis."""
    service = DcrService(db)
    return service.get_dcr_visit_by_id(visit_id, current_user)


@router.get(
    "/summary",
    response_model=DcrDailySummary,
    summary="Get daily DCR metrics and call counts",
)
def get_daily_summary(
    dcr_date: date = Query(default_factory=ist_today),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DcrDailySummary:
    """Get metrics for today or selected date."""
    service = DcrService(db)
    return service.get_daily_summary(current_user, dcr_date)


# 2. PRE-CALL PLANNING (Feature 8)
@router.post(
    "/plans",
    dependencies=[Depends(require_territory_assignment)],
    response_model=PlannedVisitResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create planned customer visit",
)
def create_planned_visit(
    payload: PlannedVisitCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PlannedVisitResponse:
    """Add a customer to today or future plan."""
    service = DcrService(db)
    return service.create_planned_visit(payload, current_user)


@router.get(
    "/plans",
    response_model=list[PlannedVisitResponse],
    summary="List planned visits",
)
def list_planned_visits(
    plan_date: date | None = Query(default=None),
    status: str | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PlannedVisitResponse]:
    """Fetch user's planned calls."""
    service = DcrService(db)
    return service.list_planned_visits(
        current_user=current_user,
        plan_date=plan_date,
        status=status,
        skip=skip,
        limit=limit,
    )


# 3. FOLLOW-UPS (Feature 23)
@router.post(
    "/follow-ups",
    dependencies=[Depends(require_territory_assignment)],
    response_model=FollowUpResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create customer follow-up",
)
def create_follow_up(
    payload: FollowUpCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FollowUpResponse:
    """Create actionable follow-up reminder."""
    service = DcrService(db)
    return service.create_follow_up(payload, current_user)


@router.get(
    "/follow-ups",
    response_model=list[FollowUpResponse],
    summary="List customer follow-ups",
)
def list_follow_ups(
    status: str | None = Query(default=None),
    overdue_only: bool = Query(default=False),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[FollowUpResponse]:
    """Fetch pending or overdue follow-ups."""
    service = DcrService(db)
    return service.list_follow_ups(
        current_user=current_user,
        status=status,
        overdue_only=overdue_only,
        skip=skip,
        limit=limit,
    )


@router.post(
    "/follow-ups/{follow_up_id}/complete",
    dependencies=[Depends(require_territory_assignment)],
    response_model=FollowUpResponse,
    summary="Mark follow-up as completed",
)
def complete_follow_up(
    follow_up_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FollowUpResponse:
    """Close completed follow-up."""
    service = DcrService(db)
    return service.complete_follow_up(follow_up_id, current_user)
