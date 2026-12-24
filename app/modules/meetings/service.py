"""Meetings business logic service."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.locking import lock_row
from app.core.visibility import team_subtree_ids
from app.modules.audit.service import AuditService
from app.modules.meetings.models import Meeting
from app.modules.meetings.schemas import (
    MeetingCreateRequest,
    MeetingFieldDef,
    MeetingResponse,
    MeetingSummaryResponse,
    MeetingTypeInfo,
)
from app.modules.meetings.types import MEETING_TYPES, get_type, validate_details
from app.modules.notifications import events as notification_events
from app.modules.users.models import ManagerMRAssignment, User

ADMIN_CODES = ("ADMIN", "ERP ADMIN")
CREATABLE_STATUSES = ("DRAFT", "APPLIED")


class MeetingService:
    """Service handling meeting workflow (Drafts, Applied, Received, View All)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Visibility / authorization helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _role(user: User) -> str:
        return user.role.code if user.role else ""

    def _team_ids(self, manager_id: int):
        """Subquery of MR ids actively assigned to the manager."""
        return self.db.query(ManagerMRAssignment.mr_id).filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )

    def _involvement(self, user: User):
        """Meetings a non-admin may see: ones they created or organise, plus their whole team's (managers)."""
        clauses = [Meeting.created_by_id == user.id, Meeting.organiser_id == user.id]
        if self._role(user) == "MANAGER":
            clauses.append(Meeting.created_by_id.in_(team_subtree_ids(self.db, user.id) or [0]))
        return or_(*clauses)

    def _can_decide_scope(self, meeting: Meeting, user: User) -> bool:
        """Admins decide any meeting; managers those they organise or their DIRECT team created."""
        if self._role(user) in ADMIN_CODES:
            return True
        if self._role(user) != "MANAGER":
            return False
        if meeting.organiser_id == user.id:
            return True
        return (
            self._team_ids(user.id).filter(ManagerMRAssignment.mr_id == meeting.created_by_id).first()
            is not None
        )

    def _to_response(self, m: Meeting) -> MeetingResponse:
        return MeetingResponse(
            id=m.id,
            agenda=m.agenda,
            meeting_type=m.meeting_type,
            start_date=m.start_date,
            end_date=m.end_date,
            created_by_id=m.created_by_id,
            created_by_name=m.created_by_user.full_name if m.created_by_user else None,
            organiser_id=m.organiser_id,
            organiser_name=m.organiser_user.full_name if m.organiser_user else None,
            location=m.location,
            status=m.status,
            remarks=m.remarks,
            details=m.details,
            created_at=m.created_at,
            updated_at=m.updated_at,
        )

    def get_summary(self, user: User) -> MeetingSummaryResponse:
        """Calculate tile counts for workflow inbox."""
        is_admin = bool(user.role and user.role.code in ["ADMIN", "ERP ADMIN"])

        # Drafts: created by user with status DRAFT
        drafts = (
            self.db.query(func.count(Meeting.id))
            .filter(
                Meeting.created_by_id == user.id,
                Meeting.status == "DRAFT",
                Meeting.is_active == True,
            )
            .scalar()
            or 0
        )

        # Applied: submitted by user with status APPLIED
        applied = (
            self.db.query(func.count(Meeting.id))
            .filter(
                Meeting.created_by_id == user.id,
                Meeting.status == "APPLIED",
                Meeting.is_active == True,
            )
            .scalar()
            or 0
        )

        # Received: waiting for user's action (as organiser, or all pending for admin)
        if is_admin:
            received = (
                self.db.query(func.count(Meeting.id))
                .filter(
                    Meeting.status == "APPLIED",
                    Meeting.created_by_id != user.id,
                    Meeting.is_active == True,
                )
                .scalar()
                or 0
            )
        else:
            received = (
                self.db.query(func.count(Meeting.id))
                .filter(
                    self._involvement(user),
                    Meeting.created_by_id != user.id,
                    Meeting.status == "APPLIED",
                    Meeting.is_active == True,
                )
                .scalar()
                or 0
            )

        # Total accessible meetings
        total_q = self.db.query(func.count(Meeting.id)).filter(Meeting.is_active == True)
        if not is_admin:
            total_q = total_q.filter(self._involvement(user))
        total = total_q.scalar() or 0

        return MeetingSummaryResponse(
            drafts=drafts,
            applied=applied,
            received=received,
            total=total,
        )

    def list_meetings(
        self,
        user: User,
        status_filter: str | None = None,
        search: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> list[MeetingResponse]:
        """Fetch list of meetings with optional status and search filters."""
        query = self.db.query(Meeting).filter(Meeting.is_active == True)
        if self._role(user) not in ADMIN_CODES:
            query = query.filter(self._involvement(user))

        if status_filter:
            sf = status_filter.upper().strip()
            if sf == "DRAFTS":
                query = query.filter(Meeting.created_by_id == user.id, Meeting.status == "DRAFT")
            elif sf == "APPLIED":
                query = query.filter(Meeting.created_by_id == user.id, Meeting.status == "APPLIED")
            elif sf == "RECEIVED":
                query = query.filter(Meeting.status == "APPLIED", Meeting.created_by_id != user.id)
            else:
                query = query.filter(Meeting.status == sf)

        if search:
            query = query.filter(Meeting.agenda.ilike(f"%{search.strip()}%"))

        query = query.order_by(Meeting.start_date.desc())
        items = query.offset((page - 1) * page_size).limit(page_size).all()
        return [self._to_response(m) for m in items]

    def list_types(self, user: User) -> list[MeetingTypeInfo]:
        """Meeting types with their form fields; ``can_create`` reflects the caller's role."""
        role = self._role(user)
        return [
            MeetingTypeInfo(
                value=t.value,
                label=t.label,
                can_create=role in t.create_roles,
                fields=[MeetingFieldDef(**vars(f)) for f in t.fields],
            )
            for t in MEETING_TYPES
        ]

    def create_meeting(self, payload: MeetingCreateRequest, user: User) -> MeetingResponse:
        """Create new meeting draft or applied."""
        type_def = get_type(payload.meeting_type or "CYCLE_MEETING")
        if type_def is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown meeting type '{payload.meeting_type}'.",
            )
        if self._role(user) not in type_def.create_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Your role is not permitted to create a {type_def.label}.",
            )
        try:
            details = validate_details(type_def, payload.details)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        initial_status = (payload.status or "DRAFT").upper()
        if initial_status not in CREATABLE_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A new meeting can only be saved as DRAFT or APPLIED.",
            )
        if payload.end_date < payload.start_date:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Meeting end must not be before its start.",
            )
        meeting = Meeting(
            agenda=payload.agenda,
            meeting_type=type_def.value,
            start_date=payload.start_date,
            end_date=payload.end_date,
            created_by_id=user.id,
            organiser_id=payload.organiser_id or user.id,
            location=payload.location,
            status=initial_status,
            remarks=payload.remarks,
            details=details,
        )
        self.db.add(meeting)
        self.db.flush()
        if meeting.status == "APPLIED":
            self._notify_submitted(meeting, user)
        self.db.commit()
        self.db.refresh(meeting)

        AuditService.record(
            self.db,
            user_id=user.id,
            module="MEETING",
            action="CREATE",
            entity_type="Meeting",
            entity_id=str(meeting.id),
            summary=f"Created meeting '{meeting.agenda}' ({meeting.status})",
            channel="WEB",
        )

        return self._to_response(meeting)

    def _notify_submitted(self, meeting: Meeting, user: User) -> None:
        notification_events.meeting_submitted(
            self.db, meeting.id, meeting.agenda, meeting.created_by_id, meeting.organiser_id, user
        )

    def submit_meeting(self, meeting_id: int, user: User) -> MeetingResponse:
        """Submit draft meeting for review/approval."""
        meeting = self.db.query(Meeting).filter(Meeting.id == meeting_id).first()
        if not meeting:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Meeting with ID {meeting_id} not found.",
            )
        if meeting.created_by_id != user.id and not (user.role and user.role.code == "ADMIN"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the creator can submit this draft meeting.",
            )
        if meeting.status != "DRAFT":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only a draft can be submitted; this meeting is {meeting.status}.",
            )
        meeting.status = "APPLIED"
        meeting.updated_by = user.id

        AuditService.record(
            self.db,
            user_id=user.id,
            module="MEETING",
            action="SUBMIT",
            entity_type="Meeting",
            entity_id=str(meeting.id),
            summary=f"Submitted meeting '{meeting.agenda}' for approval",
            channel="WEB",
        )
        self._notify_submitted(meeting, user)
        self.db.commit()
        self.db.refresh(meeting)
        return self._to_response(meeting)

    def decide_meeting(
        self, meeting_id: int, decision: str, user: User, remarks: str | None = None
    ) -> MeetingResponse:
        """Approve or Reject an applied meeting (admins, or the managing/organising manager)."""
        if self._role(user) not in (*ADMIN_CODES, "MANAGER"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You are not permitted to approve or reject meetings.",
            )
        lock_row(self.db, Meeting, meeting_id)  # a meeting can be decided only once
        meeting = self.db.query(Meeting).filter(Meeting.id == meeting_id).first()
        if not meeting or not self._can_decide_scope(meeting, user):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Meeting with ID {meeting_id} not found.",
            )
        # Existing behaviour kept: an admin may decide a meeting they created; managers may not.
        if meeting.created_by_id == user.id and self._role(user) not in ADMIN_CODES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You cannot decide your own meeting.",
            )
        if meeting.status != "APPLIED":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only applied meetings can be decided; this meeting is {meeting.status}.",
            )
        decision_upper = decision.upper().strip()
        if decision_upper not in ["APPROVED", "REJECTED"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid meeting decision '{decision}'.",
            )
        meeting.status = decision_upper
        if remarks:
            meeting.remarks = remarks
        meeting.updated_by = user.id

        AuditService.record(
            self.db,
            user_id=user.id,
            module="MEETING",
            action=decision_upper,
            entity_type="Meeting",
            entity_id=str(meeting.id),
            summary=f"Marked meeting '{meeting.agenda}' as {decision_upper}",
            channel="WEB",
        )
        notification_events.meeting_decided(
            self.db, meeting.id, meeting.agenda, meeting.created_by_id, meeting.organiser_id, decision_upper, remarks, user
        )
        self.db.commit()
        self.db.refresh(meeting)
        return self._to_response(meeting)
