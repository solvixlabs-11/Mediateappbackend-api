"""Approval engine database repository."""

from __future__ import annotations

from sqlalchemy import func, or_
from sqlalchemy.orm import Session, lazyload, load_only, selectinload

from app.modules.approvals.models import ApprovalHistory, ApprovalRequest
from app.modules.users.models import ManagerMRAssignment, User


def _list_load_options():
    """People shown on a list of requests, fetched once per page (was one query per request and per decision).

    Only the name and e-mail are shown, so the users' own role / profile / permission loads are skipped."""
    person = (load_only(User.id, User.full_name, User.email), lazyload("*"))
    return (
        selectinload(ApprovalRequest.requester).options(*person),
        selectinload(ApprovalRequest.history).selectinload(ApprovalHistory.approver).options(*person),
    )


class ApprovalRepository:
    """Repository handling approval requests, history, and scope queries."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, request_id: int) -> ApprovalRequest | None:
        """Fetch approval request by primary key."""
        return self.db.query(ApprovalRequest).filter(ApprovalRequest.id == request_id).first()

    def get_by_entity(self, entity_type: str, entity_id: int) -> ApprovalRequest | None:
        """Fetch approval request by linked entity."""
        return (
            self.db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.entity_type == entity_type,
                ApprovalRequest.entity_id == entity_id,
            )
            .first()
        )

    def create_request(
        self,
        entity_type: str,
        entity_id: int,
        requester_id: int,
        title: str,
        details: str | None = None,
        total_steps: int = 1,
    ) -> ApprovalRequest:
        """Create new pending approval request."""
        req = ApprovalRequest(
            entity_type=entity_type,
            entity_id=entity_id,
            requester_id=requester_id,
            status="PENDING",
            current_step=1,
            total_steps=total_steps,
            title=title,
            details=details,
        )
        self.db.add(req)
        self.db.flush()
        return req

    def add_history(
        self,
        request_id: int,
        approver_id: int,
        decision: str,
        comments: str | None = None,
    ) -> ApprovalHistory:
        """Record an approval decision in the history log."""
        hist = ApprovalHistory(
            request_id=request_id,
            approver_id=approver_id,
            decision=decision,
            comments=comments,
        )
        self.db.add(hist)
        self.db.flush()
        return hist

    def get_inbox_for_manager(self, manager_id: int) -> list[ApprovalRequest]:
        """Fetch pending approval requests for all MRs reporting to this manager."""
        mr_ids = [
            row[0]
            for row in self.db.query(ManagerMRAssignment.mr_id)
            .filter(
                ManagerMRAssignment.manager_id == manager_id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        ]
        if not mr_ids:
            return []

        return (
            self.db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.status == "PENDING",
                ApprovalRequest.requester_id.in_(mr_ids),
            )
            .options(*_list_load_options())
            .order_by(ApprovalRequest.created_at.desc())
            .all()
        )

    def get_history_for_manager(self, manager_id: int, limit: int = 100) -> list[ApprovalRequest]:
        """Decided (non-pending) requests from the manager's active team, or decided by the manager."""
        team_ids = self.db.query(ManagerMRAssignment.mr_id).filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        decided_by_me = self.db.query(ApprovalHistory.request_id).filter(
            ApprovalHistory.approver_id == manager_id
        )
        return (
            self.db.query(ApprovalRequest)
            .filter(
                ApprovalRequest.status != "PENDING",
                or_(
                    ApprovalRequest.requester_id.in_(team_ids),
                    ApprovalRequest.id.in_(decided_by_me),
                ),
            )
            .options(*_list_load_options())
            .order_by(ApprovalRequest.updated_at.desc(), ApprovalRequest.id.desc())
            .limit(limit)
            .all()
        )

    def get_all_history(self, limit: int = 100) -> list[ApprovalRequest]:
        """Admin view of recently decided requests across the organization."""
        return (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.status != "PENDING")
            .options(*_list_load_options())
            .order_by(ApprovalRequest.updated_at.desc(), ApprovalRequest.id.desc())
            .limit(limit)
            .all()
        )

    def get_all_pending(self) -> list[ApprovalRequest]:
        """Admin view of all pending requests across organization."""
        return (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.status == "PENDING")
            .options(*_list_load_options())
            .order_by(ApprovalRequest.created_at.desc())
            .all()
        )

    def get_my_requests(
        self, requester_id: int, limit: int | None = None, offset: int = 0
    ) -> list[ApprovalRequest]:
        """Fetch the requests created by this user (newest first; one page when ``limit`` is given)."""
        query = (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.requester_id == requester_id)
            .options(*_list_load_options())
        )
        if limit is None:
            return query.order_by(ApprovalRequest.created_at.desc()).all()  # full list, unchanged
        # A page: id breaks ties so consecutive pages never repeat or skip a row.
        return (
            query.order_by(ApprovalRequest.created_at.desc(), ApprovalRequest.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

    # Badge counts: the same rows the PENDING inbox lists, counted in the database instead of loaded.
    def count_all_pending(self) -> int:
        """Admin: every pending request (as ``get_all_pending``)."""
        return (
            self.db.query(func.count(ApprovalRequest.id)).filter(ApprovalRequest.status == "PENDING").scalar()
            or 0
        )

    def count_inbox_for_manager(self, manager_id: int) -> int:
        """Manager: pending requests of their active team (as ``get_inbox_for_manager``)."""
        team_ids = self.db.query(ManagerMRAssignment.mr_id).filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        return (
            self.db.query(func.count(ApprovalRequest.id))
            .filter(ApprovalRequest.status == "PENDING", ApprovalRequest.requester_id.in_(team_ids))
            .scalar()
            or 0
        )

    def count_my_pending(self, requester_id: int) -> int:
        """MR: their own pending requests (as the MR branch of the inbox)."""
        return (
            self.db.query(func.count(ApprovalRequest.id))
            .filter(ApprovalRequest.requester_id == requester_id, ApprovalRequest.status == "PENDING")
            .scalar()
            or 0
        )
