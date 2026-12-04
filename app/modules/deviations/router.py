"""Route deviation REST endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.deviations.schemas import (
    DeviationCreateRequest,
    DeviationDecisionRequest,
    DeviationResponse,
)
from app.modules.deviations.service import DeviationService
from app.modules.users.models import User

router = APIRouter(prefix="/deviations", tags=["Deviations"])


@router.get("", response_model=list[DeviationResponse], summary="List route deviations (scoped to caller)")
def list_deviations(
    status: str | None = Query(default=None, description="SUBMITTED, APPROVED or REJECTED"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DeviationResponse]:
    return DeviationService(db).list(current_user, status, limit, offset)


@router.post("", response_model=DeviationResponse, status_code=status.HTTP_201_CREATED, summary="Submit a route deviation")
def create_deviation(
    payload: DeviationCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeviationResponse:
    return DeviationService(db).create(payload, current_user)


@router.post("/{deviation_id}/approve", response_model=DeviationResponse, summary="Approve a deviation")
def approve_deviation(
    deviation_id: int,
    payload: DeviationDecisionRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeviationResponse:
    return DeviationService(db).decide(deviation_id, "APPROVED", current_user, payload.remarks if payload else None)


@router.post("/{deviation_id}/reject", response_model=DeviationResponse, summary="Reject a deviation")
def reject_deviation(
    deviation_id: int,
    payload: DeviationDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeviationResponse:
    return DeviationService(db).decide(deviation_id, "REJECTED", current_user, payload.remarks)
