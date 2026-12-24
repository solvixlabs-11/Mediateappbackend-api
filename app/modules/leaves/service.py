"""Leave Management business logic service."""

from __future__ import annotations

from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.locking import lock_row, lock_user
from app.core.timezone import ist_today
from app.core.visibility import visible_user_ids
from app.modules.approvals.models import ApprovalRequest
from app.modules.approvals.repository import ApprovalRepository
from app.modules.leaves.models import LeaveRequest
from app.modules.leaves.repository import LeaveRepository
from app.modules.leaves.schemas import (
    LeaveApplyRequest,
    LeaveBalanceResponse,
    LeaveResponse,
)
from app.modules.notifications.events import approver_ids_for, notify_once
from app.modules.users.models import User

BALANCE_FIELD = {
    "CASUAL": "casual_leave_balance",
    "SICK": "sick_leave_balance",
    "EARNED": "earned_leave_balance",
}


def leave_days(start: date, end: date, requested: float | None) -> float:
    """Days a leave takes from the balance, decided by the server (owner decision: calendar days, Sundays included).

    A one-day leave may be a half day (0.5); any longer leave counts every date from start to end. The number typed
    in the app is not trusted (a 10-day leave sent as "1 day" used to deduct 1)."""
    if end == start:
        return 0.5 if requested is not None and requested <= 0.5 else 1.0
    return float((end - start).days + 1)


def pending_days(db: Session, user_id: int, leave_type: str, year: int, exclude_id: int | None = None) -> float:
    """Days already asked for in PENDING leaves of this type and year; they are reserved against the balance."""
    q = db.query(func.coalesce(func.sum(LeaveRequest.days_count), 0.0)).filter(
        LeaveRequest.user_id == user_id,
        LeaveRequest.leave_type == leave_type,
        LeaveRequest.status == "PENDING",
        LeaveRequest.start_date >= date(year, 1, 1),
        LeaveRequest.start_date <= date(year, 12, 31),
    )
    if exclude_id is not None:
        q = q.filter(LeaveRequest.id != exclude_id)
    return float(q.scalar() or 0.0)


class LeaveService:
    """Service enforcing BR-09 (no overlap) and BR-10 (balance restoration on cancel)."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = LeaveRepository(db)
        self.approval_repo = ApprovalRepository(db)

    def _to_response(self, leave: LeaveRequest) -> LeaveResponse:
        return LeaveResponse(
            id=leave.id,
            user_id=leave.user_id,
            user_name=leave.user.full_name if leave.user else None,
            leave_type=leave.leave_type,
            start_date=leave.start_date,
            end_date=leave.end_date,
            days_count=leave.days_count,
            reason=leave.reason,
            status=leave.status,
            approval_request_id=leave.approval_request_id,
            rejection_reason=leave.rejection_reason,
            created_at=leave.created_at,
            updated_at=leave.updated_at,
        )

    def get_balances(self, user: User, year: int | None = None) -> LeaveBalanceResponse:
        """Fetch current annual leave balances."""
        target_year = year or ist_today().year
        bal = self.repo.get_or_create_balance(user.id, target_year)
        self.db.commit()
        self.db.refresh(bal)
        total = bal.casual_leave_balance + bal.sick_leave_balance + bal.earned_leave_balance
        return LeaveBalanceResponse(
            year=bal.year,
            casual_leave_balance=bal.casual_leave_balance,
            sick_leave_balance=bal.sick_leave_balance,
            earned_leave_balance=bal.earned_leave_balance,
            total_balance=total,
        )

    def apply_leave(self, payload: LeaveApplyRequest, user: User) -> LeaveResponse:
        """Apply for leave with BR-09 overlap check and balance validation."""
        lock_user(self.db, user.id)  # overlap check + insert must not interleave
        # Idempotency check with client_uuid
        if payload.client_uuid:
            existing = self.repo.get_by_client_uuid(payload.client_uuid, user.id)
            if existing:
                return self._to_response(existing)

        if payload.end_date < payload.start_date:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Leave end date cannot precede start date.",
            )

        # BR-09: Overlap prevention
        if self.repo.has_overlapping_leave(user.id, payload.start_date, payload.end_date):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A leave request already exists overlapping this date window.",
            )

        # Validate leave type and balance
        l_type = payload.leave_type.upper().strip()
        if l_type not in ("CASUAL", "SICK", "EARNED"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Leave type must be 'CASUAL', 'SICK', or 'EARNED'.",
            )

        days = leave_days(payload.start_date, payload.end_date, payload.days_count)
        bal = self.repo.get_or_create_balance(user.id, payload.start_date.year)
        balance = getattr(bal, BALANCE_FIELD[l_type])
        reserved = pending_days(self.db, user.id, l_type, payload.start_date.year)
        available = balance - reserved

        if days > available:
            detail = f"Insufficient {l_type} leave balance. Available: {available:g} day(s)"
            if reserved:
                detail += f" ({balance:g} minus {reserved:g} already requested in pending leaves)"
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=detail + f"; this leave needs {days:g}.",
            )

        leave = self.repo.create(
            user_id=user.id,
            leave_type=l_type,
            start_date=payload.start_date,
            end_date=payload.end_date,
            days_count=days,
            reason=payload.reason,
            client_uuid=payload.client_uuid,
        )

        # Dispatch approval request into the manager's inbox
        approval_req = self.approval_repo.create_request(
            entity_type="LEAVE",
            entity_id=leave.id,
            requester_id=user.id,
            title=f"Leave: {l_type} ({leave.days_count} days from {leave.start_date})",
            details=f"Reason: {leave.reason}",
        )
        leave.approval_request_id = approval_req.id

        # Tell the approver (the requester's Manager, or the Admins when there is none); they can decide from it.
        window = (
            f"{leave.start_date:%d %b %Y}"
            if leave.start_date == leave.end_date
            else f"{leave.start_date:%d %b %Y} to {leave.end_date:%d %b %Y}"
        )
        notify_once(
            self.db,
            lambda: approver_ids_for(self.db, user.id),
            notification_type="LEAVE",
            title="Leave request",
            body=f"{user.full_name} requested {l_type.title()} leave for {window} ({leave.days_count:g} day(s)).",
            reference_id=f"leave:{approval_req.id}:SUBMITTED",
        )

        self.db.commit()
        self.db.refresh(leave)
        return self._to_response(leave)

    def cancel_leave(self, leave_id: int, user: User) -> LeaveResponse:
        """Cancel a leave request and restore balance if already approved (BR-10)."""
        leave = lock_row(self.db, LeaveRequest, leave_id)  # two cancels at once must not both give days back
        if not leave:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Leave request {leave_id} not found.",
            )

        if leave.user_id != user.id and (user.role and user.role.code != "ADMIN"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You can only cancel your own leave requests.",
            )

        if leave.status == "CANCELLED":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Leave request is already cancelled.",
            )

        was_approved = leave.status == "APPROVED"
        leave.status = "CANCELLED"

        # Close any still-pending approval so it cannot be decided on a cancelled leave.
        if leave.approval_request_id:
            pending_req = (
                self.db.query(ApprovalRequest)
                .filter(
                    ApprovalRequest.id == leave.approval_request_id,
                    ApprovalRequest.status == "PENDING",
                )
                .first()
            )
            if pending_req:
                pending_req.status = "CANCELLED"

        # BR-10: give back exactly what the approval deducted (approval deducts the full days_count, never capped)
        if was_approved and leave.leave_type in BALANCE_FIELD:
            bal = self.repo.get_or_create_balance(leave.user_id, leave.start_date.year)
            field = BALANCE_FIELD[leave.leave_type]
            setattr(bal, field, getattr(bal, field) + leave.days_count)

        self.db.commit()
        self.db.refresh(leave)
        return self._to_response(leave)

    def list_leaves(
        self, current_user: User, limit: int | None = None, offset: int = 0
    ) -> list[LeaveResponse]:
        """List leaves scoped to user (newest first; one page when ``limit`` is given)."""
        leaves = self.repo.list_leaves(
            user_ids=visible_user_ids(self.db, current_user), limit=limit, offset=offset
        )
        return [self._to_response(item) for item in leaves]
