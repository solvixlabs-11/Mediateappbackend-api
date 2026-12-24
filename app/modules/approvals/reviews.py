"""Manager/Admin review of attendance and visit submissions (approve / reject)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.approvals.models import RecordReview
from app.modules.attendance.models import Attendance
from app.modules.audit.service import AuditService
from app.modules.dcr.models import DcrVisit
from app.modules.notifications.events import record_reviewed
from app.modules.users.models import ManagerMRAssignment, User

ADMIN_CODES = ("ADMIN", "ERP ADMIN")

router = APIRouter(prefix="/approvals/reviews", tags=["Approvals"])

EntityType = Literal["ATTENDANCE", "VISIT"]


class ReviewDecisionRequest(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    comments: str | None = Field(default=None, max_length=500)


class ReviewOut(BaseModel):
    id: int
    entity_type: str
    entity_id: int
    owner_id: int
    reviewer_id: int
    decision: str
    comments: str | None = None
    created_at: str


class ReviewStatusOut(BaseModel):
    entity_id: int
    decision: str | None = None  # None = still awaiting review


def _role(user: User) -> str:
    return user.role.code if user.role else ""


def _team_ids(db: Session, manager_id: int) -> list[int]:
    return [
        r[0]
        for r in db.query(ManagerMRAssignment.mr_id)
        .filter(
            ManagerMRAssignment.manager_id == manager_id,
            ManagerMRAssignment.is_active == True,  # noqa: E712
            ManagerMRAssignment.unassigned_at.is_(None),
        )
        .all()
    ]


def _owner_of(db: Session, entity_type: str, entity_id: int) -> int | None:
    if entity_type == "ATTENDANCE":
        row = db.query(Attendance.user_id).filter(Attendance.id == entity_id).first()
    else:
        row = db.query(DcrVisit.user_id).filter(DcrVisit.id == entity_id).first()
    return row[0] if row else None


def _visible_owner_ids(db: Session, user: User) -> list[int] | None:
    """None = everyone (admin); otherwise the user ids whose records this user may review/see."""
    role = _role(user)
    if role in ADMIN_CODES:
        return None
    if role == "MANAGER":
        return _team_ids(db, user.id)
    return [user.id]


def _out(r: RecordReview) -> ReviewOut:
    return ReviewOut(
        id=r.id,
        entity_type=r.entity_type,
        entity_id=r.entity_id,
        owner_id=r.owner_id,
        reviewer_id=r.reviewer_id,
        decision=r.decision,
        comments=r.comments,
        created_at=r.created_at.isoformat(),
    )


@router.post(
    "/{entity_type}/{entity_id}/decision",
    response_model=ReviewOut,
    summary="Approve or reject a submission",
)
def decide(
    entity_type: EntityType,
    entity_id: int,
    payload: ReviewDecisionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ReviewOut:
    role = _role(current_user)
    if role not in (*ADMIN_CODES, "MANAGER"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You are not permitted to approve or reject."
        )

    owner_id = _owner_of(db, entity_type, entity_id)
    # A manager cannot tell "does not exist" from "belongs to someone outside my team"
    if owner_id is None or (role == "MANAGER" and owner_id not in _team_ids(db, current_user.id)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found.")
    if owner_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="You cannot review your own submission."
        )
    if payload.decision == "REJECTED" and not (payload.comments or "").strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A reason is required when rejecting.",
        )

    latest = (
        db.query(RecordReview)
        .filter(RecordReview.entity_type == entity_type, RecordReview.entity_id == entity_id)
        .order_by(RecordReview.id.desc())
        .first()
    )
    # Managers decide once; only an Admin may supersede an earlier decision (history is kept)
    if latest is not None and role == "MANAGER":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This submission was already {latest.decision.lower()}.",
        )

    review = RecordReview(
        entity_type=entity_type,
        entity_id=entity_id,
        owner_id=owner_id,
        reviewer_id=current_user.id,
        decision=payload.decision,
        comments=(payload.comments or None),
    )
    db.add(review)
    # The visit carries its latest decision, so every count (dashboard, reports, last visit) leaves a rejected
    # visit out and takes it back in if an Admin later approves it. History stays in record_reviews.
    if entity_type == "VISIT":
        db.query(DcrVisit).filter(DcrVisit.id == entity_id).update(
            {DcrVisit.status: payload.decision}, synchronize_session=False
        )
    db.flush()
    AuditService.record(
        db,
        user_id=current_user.id,
        module="APPROVALS",
        action=payload.decision,
        entity_type=entity_type.title(),
        entity_id=str(entity_id),
        request_id=getattr(current_user, "request_id", None),
        summary=(
            f"{role} {current_user.id} {payload.decision.lower()} "
            f"{entity_type.lower()} #{entity_id} of user {owner_id}"
        ),
        details=payload.comments,
        before={"review": latest.decision if latest else "PENDING"},
        after={"review": payload.decision, "reviewer_id": current_user.id, "owner_id": owner_id},
        ip_address=getattr(current_user, "request_ip", None),
    )
    day_column, id_column = (
        (Attendance.date, Attendance.id) if entity_type == "ATTENDANCE" else (DcrVisit.dcr_date, DcrVisit.id)
    )
    day = db.query(day_column).filter(id_column == entity_id).scalar()
    record_reviewed(
        db, entity_type, entity_id, review.id, owner_id, payload.decision, payload.comments, f"{day:%d %b %Y}",
        current_user,
    )
    db.commit()
    db.refresh(review)
    return _out(review)


@router.get("/status", response_model=list[ReviewStatusOut], summary="Latest review decision per record")
def review_status(
    entity_type: EntityType,
    ids: str = Query(..., description="Comma separated record ids", max_length=2000),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ReviewStatusOut]:
    wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()][:200]
    visible = _visible_owner_ids(db, current_user)
    q = db.query(RecordReview).filter(
        RecordReview.entity_type == entity_type, RecordReview.entity_id.in_(wanted)
    )
    if visible is not None:
        q = q.filter(RecordReview.owner_id.in_(visible))
    latest: dict[int, str] = {}
    for r in q.order_by(RecordReview.id.asc()).all():
        latest[r.entity_id] = r.decision
    return [ReviewStatusOut(entity_id=i, decision=latest.get(i)) for i in wanted]


@router.get(
    "/history/{entity_type}/{entity_id}",
    response_model=list[ReviewOut],
    summary="Review history of a record",
)
def review_history(
    entity_type: EntityType,
    entity_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ReviewOut]:
    owner_id = _owner_of(db, entity_type, entity_id)
    visible = _visible_owner_ids(db, current_user)
    if owner_id is None or (visible is not None and owner_id not in visible):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found.")
    rows = (
        db.query(RecordReview)
        .filter(RecordReview.entity_type == entity_type, RecordReview.entity_id == entity_id)
        .order_by(RecordReview.id.asc())
        .all()
    )
    return [_out(r) for r in rows]
