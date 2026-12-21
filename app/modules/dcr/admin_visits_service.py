"""Service for Admin Visits management: Delete My Visits, side-effect rollbacks, and restores."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import desc, func
from sqlalchemy.orm import Session, joinedload

from app.core.config import get_settings
from app.modules.audit.service import AuditService
from app.modules.customers.naming import doctor_display_name
from app.modules.dcr.admin_visits_schemas import (
    DeleteVisitsExecuteRequest,
    DeleteVisitsExecuteResponse,
    DeleteVisitsPreviewRequest,
    DeleteVisitsPreviewResponse,
    RestoreVisitsRequest,
    RestoreVisitsResponse,
    VisitSampleItem,
)
from app.modules.dcr.models import DcrVisit, FollowUp
from app.modules.users.models import User

MAX_DELETION_LIMIT = 5000
PREVIEW_TTL = timedelta(minutes=15)
RESTORE_WINDOW_DAYS = 30


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(body: str) -> str:
    key = get_settings().SECRET_KEY.encode()
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()[:32]


def _make_preview_token(data: dict[str, Any]) -> str:
    """A signed, self-contained preview token: valid on any worker and after a server restart."""
    body = _b64(json.dumps(data, default=str, separators=(",", ":")).encode())
    return f"PV-{body}.{_sign(body)}"


def _read_preview_token(token: str) -> dict[str, Any] | None:
    if not token.startswith("PV-") or "." not in token:
        return None
    body, sig = token[3:].rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(body)):
        return None
    try:
        return json.loads(_unb64(body))
    except ValueError:
        return None


class AdminVisitsService:
    """Orchestrates bulk soft-deletion and safe restoration of field visits."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _build_preview_query(self, filters: DeleteVisitsPreviewRequest):
        query = (
            self.db.query(DcrVisit)
            .filter(DcrVisit.deleted_at.is_(None))
            .join(DcrVisit.user)
            .options(
                joinedload(DcrVisit.user),
                joinedload(DcrVisit.doctor),
                joinedload(DcrVisit.chemist),
                joinedload(DcrVisit.stockist),
            )
        )

        if filters.employee_ids:
            query = query.filter(DcrVisit.user_id.in_(filters.employee_ids))

        if filters.start_date:
            query = query.filter(DcrVisit.dcr_date >= filters.start_date)

        if filters.end_date:
            query = query.filter(DcrVisit.dcr_date <= filters.end_date)

        if filters.customer_type and filters.customer_type.upper() != "ALL":
            query = query.filter(DcrVisit.customer_type == filters.customer_type.upper())

        if filters.visit_type:
            query = query.filter(DcrVisit.visit_type == filters.visit_type)

        return query

    def get_delete_preview(
        self,
        filters: DeleteVisitsPreviewRequest,
        admin_user: User,
    ) -> DeleteVisitsPreviewResponse:
        """Calculate matching visits, generate secure preview token, and return sample."""
        query = self._build_preview_query(filters)
        total_count = query.count()

        sample_rows = query.order_by(desc(DcrVisit.dcr_date), desc(DcrVisit.id)).limit(10).all()

        sample_items: list[VisitSampleItem] = []
        for v in sample_rows:
            cust_name = None
            if v.doctor:
                cust_name = doctor_display_name(v.doctor.full_name)
            elif v.chemist:
                cust_name = v.chemist.name
            elif v.stockist:
                cust_name = v.stockist.name

            sample_items.append(
                VisitSampleItem(
                    id=v.id,
                    dcr_date=v.dcr_date,
                    customer_type=v.customer_type,
                    customer_name=cust_name,
                    employee_id=v.user_id,
                    employee_name=v.user.full_name if v.user else None,
                    city=str(getattr(v.doctor, "city_id", "")) if v.doctor else None,
                )
            )

        expires_at = datetime.now(UTC) + PREVIEW_TTL
        # The token fixes the previewed set: same filters, only visits that already existed (id <= max_id),
        # and the same count. Confirm refuses if that set changed, so it never deletes a visit the admin did not see.
        max_id = self.db.query(func.max(DcrVisit.id)).scalar() or 0  # visits recorded later are never included
        token = _make_preview_token({
            "filters": filters.model_dump(mode="json"),
            "max_id": max_id,
            "count": total_count,
            "admin_id": admin_user.id,
            "exp": int(expires_at.timestamp()),
        })

        return DeleteVisitsPreviewResponse(
            total_matching_visits=total_count,
            preview_token=token,
            expires_at=expires_at,
            max_limit_allowed=MAX_DELETION_LIMIT,
            sample_visits=sample_items,
        )

    def execute_delete(
        self,
        payload: DeleteVisitsExecuteRequest,
        admin_user: User,
    ) -> DeleteVisitsExecuteResponse:
        """Execute soft delete in ONE atomic transaction with side-effect reversals (BR-11)."""
        cached = _read_preview_token(payload.preview_token)
        now = datetime.now(UTC)

        if not cached or cached.get("exp", 0) < now.timestamp() or cached.get("admin_id") != admin_user.id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Deletion preview token has expired or is invalid. Please request a new preview.",
            )

        filters = DeleteVisitsPreviewRequest(**cached["filters"])
        query = self._build_preview_query(filters).filter(DcrVisit.id <= int(cached["max_id"]))
        visits = query.limit(MAX_DELETION_LIMIT + 1).all()

        if not visits:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No active visits matched the deletion criteria.",
            )
        if len(visits) > MAX_DELETION_LIMIT:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"More than {MAX_DELETION_LIMIT} visits match. Narrow the filters and preview again.",
            )
        if len(visits) != int(cached["count"]):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"The matching visits changed since the preview ({cached['count']} then, {len(visits)} now). "
                       "Please preview again.",
            )

        follow_ups_cancelled = 0
        # The batch id stored on the visits and on the follow-ups this delete cancels (used by restore)
        deletion_token = f"DEL-{uuid.uuid4().hex[:16].upper()}"

        for v in visits:
            v.deleted_at = now
            v.deleted_by_id = admin_user.id
            v.deletion_reason = payload.reason
            v.deletion_token = deletion_token

            # Side effect: cancel only the still-open follow-ups of this visit. COMPLETED ones are finished work and
            # stay as they are. Each one cancelled here is tagged with the batch so restore re-opens exactly these.
            follow_ups = (
                self.db.query(FollowUp)
                .filter(FollowUp.dcr_visit_id == v.id, FollowUp.status == "PENDING")
                .all()
            )
            for f in follow_ups:
                f.status = "CANCELLED"
                f.deletion_token = deletion_token
                follow_ups_cancelled += 1

        # Audit logging (mandatory for admin destructive operations)
        AuditService.record(
            self.db,
            user_id=admin_user.id,
            module="dcr",
            action="DELETE_MY_VISITS",
            entity_type="dcr_visit",
            entity_id=None,
            summary=f"Admin soft-deleted {len(visits)} field visits batch #{deletion_token}. Reason: {payload.reason}",
            after={
                "deleted_count": len(visits),
                "follow_ups_cancelled": follow_ups_cancelled,
                "reason": payload.reason,
                "deletion_token": deletion_token,
            },
        )

        self.db.commit()

        return DeleteVisitsExecuteResponse(
            deleted_count=len(visits),
            follow_ups_cancelled=follow_ups_cancelled,
            deletion_token=deletion_token,
            message=f"Successfully soft-deleted {len(visits)} visits. Their follow-ups were cancelled.",
        )

    def restore_visits(
        self,
        payload: RestoreVisitsRequest,
        admin_user: User,
    ) -> RestoreVisitsResponse:
        """Restore soft-deleted visits within the allowed retention window."""
        query = self.db.query(DcrVisit).filter(DcrVisit.deleted_at.isnot(None))

        if payload.deletion_token:
            query = query.filter(DcrVisit.deletion_token == payload.deletion_token)
        elif payload.visit_ids:
            query = query.filter(DcrVisit.id.in_(payload.visit_ids))
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Either deletion_token or visit_ids must be provided to restore visits.",
            )

        visits = query.all()
        if not visits:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No soft-deleted visits found matching the criteria.",
            )

        # Only visits deleted within the retention window can be restored
        now = datetime.now(UTC)
        follow_ups_restored = 0
        restored = 0
        expired = 0

        for v in visits:
            if v.deleted_at:
                # Naive or tz-aware safety
                del_time = v.deleted_at.replace(tzinfo=UTC) if v.deleted_at.tzinfo is None else v.deleted_at
                if (now - del_time).days > RESTORE_WINDOW_DAYS:
                    expired += 1
                    continue

            batch = v.deletion_token
            v.deleted_at = None
            v.deleted_by_id = None
            v.deletion_reason = None
            v.deletion_token = None
            restored += 1

            # Re-open only the follow-ups that this visit's delete cancelled (tagged with its batch). Follow-ups the
            # MR completed or cancelled themselves keep their status.
            if batch:
                follow_ups = (
                    self.db.query(FollowUp)
                    .filter(
                        FollowUp.dcr_visit_id == v.id,
                        FollowUp.status == "CANCELLED",
                        FollowUp.deletion_token == batch,
                    )
                    .all()
                )
                for f in follow_ups:
                    f.status = "PENDING"
                    f.deletion_token = None
                    follow_ups_restored += 1

        if restored == 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"None of these {expired} visit(s) can be restored: they were deleted more than "
                       f"{RESTORE_WINDOW_DAYS} days ago.",
            )

        AuditService.record(
            self.db,
            user_id=admin_user.id,
            module="dcr",
            action="RESTORE_MY_VISITS",
            entity_type="dcr_visit",
            entity_id=None,
            summary=f"Admin restored {restored} field visits. Reason: {payload.reason or 'User requested restore'}",
            after={
                "restored_count": restored,
                "skipped_expired": expired,
                "follow_ups_restored": follow_ups_restored,
            },
        )

        self.db.commit()

        message = f"Restored {restored} visit(s)."
        if expired:
            message += (f" {expired} visit(s) were not restored: they were deleted more than "
                        f"{RESTORE_WINDOW_DAYS} days ago.")
        return RestoreVisitsResponse(
            restored_count=restored,
            skipped_expired=expired,
            follow_ups_restored=follow_ups_restored,
            message=message,
        )
