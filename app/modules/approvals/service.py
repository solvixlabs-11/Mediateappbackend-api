"""Approval engine business logic service."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.locking import lock_user
from app.modules.approvals.models import ApprovalRequest
from app.modules.approvals.repository import ApprovalRepository
from app.modules.approvals.schemas import (
    ApprovalDecisionRequest,
    ApprovalHistoryResponse,
    ApprovalPendingCountResponse,
    ApprovalRequestResponse,
)
from app.modules.audit.service import AuditService
from app.modules.leaves.models import LeaveRequest
from app.modules.leaves.repository import LeaveRepository
from app.modules.leaves.service import BALANCE_FIELD
from app.modules.notifications.events import notify_once
from app.modules.tours.models import TourProgram
from app.modules.users.models import ManagerMRAssignment, User

ADMIN_ROLE_CODES = frozenset({"ADMIN", "ERP ADMIN"})
DECIDER_ROLE_CODES = ADMIN_ROLE_CODES | {"MANAGER"}

# Each approval type is authorized by its own permission and may only be decided while
# its linked entity is still in the state it was created in.
APPROVE_PERMISSION_BY_TYPE = {
    "TOUR": "tours:approve",
    "LEAVE": "leaves:approve",
}
PENDING_ENTITY_STATUS_BY_TYPE = {
    "TOUR": "SUBMITTED",
    "LEAVE": "PENDING",
}


class ApprovalService:
    """Service handling multi-step approvals for Tours and Leaves."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = ApprovalRepository(db)

    def _to_response(self, req: ApprovalRequest) -> ApprovalRequestResponse:
        """Map ORM ApprovalRequest to Pydantic response."""
        history_list = [
            ApprovalHistoryResponse(
                id=h.id,
                request_id=h.request_id,
                approver_id=h.approver_id,
                approver_name=h.approver.full_name if h.approver else None,
                decision=h.decision,
                comments=h.comments,
                decided_at=h.decided_at,
            )
            for h in req.history
        ]

        return ApprovalRequestResponse(
            id=req.id,
            entity_type=req.entity_type,
            entity_id=req.entity_id,
            requester_id=req.requester_id,
            requester_name=req.requester.full_name if req.requester else None,
            requester_email=req.requester.email if req.requester else None,
            status=req.status,
            current_step=req.current_step,
            total_steps=req.total_steps,
            title=req.title,
            details=req.details,
            created_at=req.created_at,
            updated_at=req.updated_at,
            history=history_list,
        )

    def get_inbox(
        self,
        current_user: User,
        scope: str = "PENDING",
        limit: int = 100,
    ) -> list[ApprovalRequestResponse]:
        """Approvals visible to the caller.

        scope PENDING (default, unchanged behaviour) lists open requests awaiting a decision;
        HISTORY lists recently decided requests within the same visibility rules. MRs only
        ever see their own requests.
        """
        role_code = current_user.role.code if current_user.role else "MR"
        history = scope == "HISTORY"
        limit = max(1, min(limit, 200))

        if role_code in ADMIN_ROLE_CODES:
            requests = (
                self.repo.get_all_history(limit) if history else self.repo.get_all_pending()
            )
        elif role_code == "MANAGER":
            requests = (
                self.repo.get_history_for_manager(current_user.id, limit)
                if history
                else self.repo.get_inbox_for_manager(current_user.id)
            )
        else:
            # MR: view their own submissions (pending or decided)
            own = self.repo.get_my_requests(current_user.id)
            requests = [r for r in own if (r.status != "PENDING") == history][:limit]

        return [self._to_response(r) for r in requests]

    def get_pending_count(self, current_user: User) -> ApprovalPendingCountResponse:
        """Count pending approval requests scoped to the current user.

        Counted in the database with the same visibility rules as ``get_inbox`` (scope PENDING), instead of
        building the whole inbox (requests, decisions and people) just to count it."""
        role_code = current_user.role.code if current_user.role else "MR"
        if role_code in ADMIN_ROLE_CODES:
            count = self.repo.count_all_pending()
        elif role_code == "MANAGER":
            count = self.repo.count_inbox_for_manager(current_user.id)
        else:
            # the MR inbox lists at most 100 (get_inbox's default limit), so the badge never showed more
            count = min(self.repo.count_my_pending(current_user.id), 100)
        return ApprovalPendingCountResponse(pending_count=count)

    def get_my_requests(
        self, current_user: User, limit: int | None = None, offset: int = 0
    ) -> list[ApprovalRequestResponse]:
        """Fetch approval requests submitted by the current user (one page when ``limit`` is given)."""
        requests = self.repo.get_my_requests(current_user.id, limit=limit, offset=offset)
        return [self._to_response(r) for r in requests]

    # ------------------------------------------------------------------
    # Authorization helpers (single source of truth for approval access)
    # ------------------------------------------------------------------
    @staticmethod
    def _role_code(user: User) -> str:
        return user.role.code if user.role else ""

    def _is_active_manager_of(self, manager_id: int, requester_id: int) -> bool:
        """True when manager_id is the active manager of requester_id."""
        return (
            self.db.query(ManagerMRAssignment.id)
            .filter(
                ManagerMRAssignment.manager_id == manager_id,
                ManagerMRAssignment.mr_id == requester_id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .first()
            is not None
        )

    def _can_view(self, req: ApprovalRequest, user: User) -> bool:
        """Admins see all; requesters see their own; managers see their team's."""
        role = self._role_code(user)
        if role in ADMIN_ROLE_CODES or req.requester_id == user.id:
            return True
        return role == "MANAGER" and self._is_active_manager_of(user.id, req.requester_id)

    def _not_found(self, request_id: int) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Approval request {request_id} not found.",
        )

    def _authorize_decision(self, req: ApprovalRequest, approver: User) -> None:
        """Raise unless approver may decide this request (role, scope, type permission)."""
        role = self._role_code(approver)
        if req.requester_id == approver.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot decide your own request.",
            )
        if role in ADMIN_ROLE_CODES:
            return
        # Managers: must manage the requester (otherwise hide the request) ...
        if not self._is_active_manager_of(approver.id, req.requester_id):
            raise self._not_found(req.id)
        # ... and hold the permission for this specific approval type.
        needed = APPROVE_PERMISSION_BY_TYPE.get(req.entity_type)
        from app.core.rbac import effective_permissions  # local import, as in core.dependencies

        held = (
            set(effective_permissions(role, {p.code for p in approver.role.permissions}))
            if approver.role
            else set()
        )
        if needed is None or needed not in held:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not permitted to decide this type of request.",
            )

    def may_decide(self, req: ApprovalRequest, user: User) -> bool:
        """True when ``user`` could approve or reject ``req`` (same checks as process_decision, without raising)."""
        if self._role_code(user) not in DECIDER_ROLE_CODES:
            return False
        try:
            self._authorize_decision(req, user)
        except HTTPException:
            return False
        return True

    def get_request_detail(self, request_id: int, current_user: User) -> ApprovalRequestResponse:
        """Fetch single approval request details (requester, their manager, or admin)."""
        req = self.repo.get_by_id(request_id)
        if not req or not self._can_view(req, current_user):
            raise self._not_found(request_id)
        return self._to_response(req)

    def process_decision(
        self,
        request_id: int,
        payload: ApprovalDecisionRequest,
        approver: User,
    ) -> ApprovalRequestResponse:
        """Process manager/admin decision (Approve / Reject) with business rules (BR-08, BR-10)."""
        # Role gate first: MRs and unknown roles learn nothing about other requests.
        if self._role_code(approver) not in DECIDER_ROLE_CODES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not permitted to approve or reject requests.",
            )

        req = self.repo.get_by_id(request_id)
        if not req:
            raise self._not_found(request_id)

        self._authorize_decision(req, approver)

        if req.status != "PENDING":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Approval request is already finalized as {req.status}.",
            )

        decision = payload.decision.upper().strip()
        if decision not in ("APPROVED", "REJECTED"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Decision must be either 'APPROVED' or 'REJECTED'.",
            )

        # BR-08: Rejection requires a mandatory comment/reason
        if decision == "REJECTED" and not payload.comments:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A comment or reason is required when rejecting a request.",
            )

        # The linked entity must exist, belong to the requester and still be pending
        # (e.g. a leave cancelled by its owner must not be resurrected by an approval).
        entity: TourProgram | LeaveRequest | None = None
        if req.entity_type == "TOUR":
            entity = self.db.query(TourProgram).filter(TourProgram.id == req.entity_id).first()
        elif req.entity_type == "LEAVE":
            entity = self.db.query(LeaveRequest).filter(LeaveRequest.id == req.entity_id).first()
        expected = PENDING_ENTITY_STATUS_BY_TYPE.get(req.entity_type)
        if (
            entity is None
            or expected is None
            or entity.user_id != req.requester_id
            or entity.status != expected
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The underlying request is no longer awaiting approval.",
            )

        # BR-10: an approval deducts the leave's full days, so the balance must cover them (no silent cap at 0).
        balance = None
        if isinstance(entity, LeaveRequest) and decision == "APPROVED" and entity.leave_type in BALANCE_FIELD:
            lock_user(self.db, entity.user_id)
            balance = LeaveRepository(self.db).get_or_create_balance(entity.user_id, entity.start_date.year)
            have = getattr(balance, BALANCE_FIELD[entity.leave_type])
            if entity.days_count > have:
                self.db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Not enough {entity.leave_type.lower()} leave balance: {have:g} day(s) left, this leave "
                           f"needs {entity.days_count:g}. Reject it, or ask the employee to apply for fewer days.",
                )

        # Atomic PENDING -> final transition: a concurrent duplicate loses with 409.
        updated = (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.id == req.id, ApprovalRequest.status == "PENDING")
            .update({"status": decision}, synchronize_session=False)
        )
        if updated != 1:
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Approval request was already decided.",
            )

        self.repo.add_history(
            request_id=req.id,
            approver_id=approver.id,
            decision=decision,
            comments=payload.comments,
        )

        entity.status = decision
        entity.rejection_reason = payload.comments if decision == "REJECTED" else None

        # BR-10: Deduct the leave's full days (checked above); cancelling gives back exactly this amount
        if balance is not None:
            field = BALANCE_FIELD[entity.leave_type]
            setattr(balance, field, getattr(balance, field) - entity.days_count)

        AuditService.record(
            self.db,
            user_id=approver.id,
            module="APPROVALS",
            action=decision,
            entity_type=req.entity_type.title(),
            entity_id=str(req.entity_id),
            request_id=getattr(approver, "request_id", None),
            summary=(
                f"{self._role_code(approver)} {approver.id} {decision.lower()} "
                f"{req.entity_type.lower()} request #{req.id} of user {req.requester_id}"
            ),
            details=payload.comments,
            before={"status": "PENDING"},
            after={"status": decision, "approval_request_id": req.id, "approver_id": approver.id},
            ip_address=getattr(approver, "request_ip", None),
        )

        if isinstance(entity, LeaveRequest):
            window = (
                f"{entity.start_date:%d %b %Y}"
                if entity.start_date == entity.end_date
                else f"{entity.start_date:%d %b %Y} to {entity.end_date:%d %b %Y}"
            )
            verb = "approved" if decision == "APPROVED" else "rejected"
            notify_once(
                self.db,
                [req.requester_id],
                notification_type="LEAVE",
                title=f"Leave {verb}",
                body=(
                    f"Your {entity.leave_type.title()} leave for {window} was {verb} by {approver.full_name}."
                    + (f" Reason: {payload.comments}" if decision == "REJECTED" else "")
                ),
                reference_id=f"leave:{req.id}:{decision}",
            )
        self.db.commit()
        self.db.refresh(req)
        return self._to_response(req)
