"""Approval engine REST API endpoints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.approvals.schemas import (
    ApprovalDecisionRequest,
    ApprovalPendingCountResponse,
    ApprovalRequestResponse,
)
from app.modules.approvals.service import ApprovalService
from app.modules.users.models import User

router = APIRouter(prefix="/approvals", tags=["Approvals"])


@router.get(
    "/inbox",
    response_model=list[ApprovalRequestResponse],
    summary="Get approvals inbox (pending, or decided history) for manager or admin",
)
def get_inbox(
    scope: Literal["PENDING", "HISTORY"] = Query(
        default="PENDING",
        description="PENDING = awaiting a decision (default); HISTORY = recently decided.",
    ),
    limit: int = Query(default=100, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ApprovalRequestResponse]:
    """Fetch approvals scoped to the user's role and hierarchy."""
    service = ApprovalService(db)
    return service.get_inbox(current_user, scope=scope, limit=limit)


@router.get(
    "/pending-count",
    response_model=ApprovalPendingCountResponse,
    summary="Get pending approvals count for current user",
)
def get_pending_count(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ApprovalPendingCountResponse:
    """Return count of pending approvals scoped to the user."""
    service = ApprovalService(db)
    return service.get_pending_count(current_user)


@router.get(
    "/my-requests",
    response_model=list[ApprovalRequestResponse],
    summary="Get approval requests submitted by current user",
)
def get_my_requests(
    limit: int | None = Query(
        default=None, ge=1, le=200, description="Page size. Omit for the full list (older app versions)."
    ),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ApprovalRequestResponse]:
    """Fetch approval requests submitted by the current user (newest first)."""
    service = ApprovalService(db)
    return service.get_my_requests(current_user, limit=limit, offset=offset)


@router.get(
    "/{request_id}",
    response_model=ApprovalRequestResponse,
    summary="Get approval request detail with audit history",
)
def get_approval_detail(
    request_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ApprovalRequestResponse:
    """Fetch approval details by request ID."""
    service = ApprovalService(db)
    return service.get_request_detail(request_id, current_user)


@router.post(
    "/{request_id}/decision",
    response_model=ApprovalRequestResponse,
    summary="Submit approve or reject decision (BR-08)",
)
def submit_decision(
    request_id: int,
    payload: ApprovalDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ApprovalRequestResponse:
    """Approve or reject a request with audit log and entity callback."""
    service = ApprovalService(db)
    return service.process_decision(request_id, payload, current_user)
