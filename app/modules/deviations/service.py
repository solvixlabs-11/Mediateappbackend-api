"""Route deviation business rules: MR submits, manager (own team) or admin decides."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy.orm import Session, joinedload

from app.core.locking import lock_row, lock_user
from app.core.visibility import can_decide_for_user, can_view_user, visible_user_ids
from app.modules.audit.service import AuditService
from app.modules.deviations.models import RouteDeviation
from app.modules.deviations.schemas import DeviationCreateRequest, DeviationResponse
from app.modules.masters.models import Area, City
from app.modules.territories.models import Territory
from app.modules.tourplan.models import TpMonthlyPlan, TpPlanEntry
from app.modules.users.models import User

ADMIN_CODES = ("ADMIN", "ERP ADMIN")


class DeviationService:
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _role(user: User) -> str:
        return user.role.code if user.role else ""

    @staticmethod
    def _to_response(d: RouteDeviation) -> DeviationResponse:
        return DeviationResponse(
            id=d.id,
            user_id=d.user_id,
            user_name=d.user.full_name if d.user else None,
            deviation_date=d.deviation_date,
            territory_id=d.territory_id,
            territory_name=d.territory.name if d.territory else None,
            city_id=d.city_id,
            city_name=d.city.name if d.city else None,
            area_id=d.area_id,
            area_name=d.area.name if d.area else None,
            reason=d.reason,
            status=d.status,
            decided_by_id=d.decided_by_id,
            decided_by_name=d.decided_by.full_name if d.decided_by else None,
            decided_at=d.decided_at,
            decision_remarks=d.decision_remarks,
            created_at=d.created_at,
            plan_entry_id=d.plan_entry_id,
        )

    def _query(self):
        return self.db.query(RouteDeviation).options(
            joinedload(RouteDeviation.user),
            joinedload(RouteDeviation.decided_by),
            joinedload(RouteDeviation.territory),
            joinedload(RouteDeviation.city),
            joinedload(RouteDeviation.area),
        ).filter(RouteDeviation.is_active == True)  # noqa: E712

    def _plan_entry_id(self, user_id: int, day) -> int | None:
        """The employee's APPROVED Tour Plan entry for the deviation's date, so the deviation is tied to the plan."""
        entry = (
            self.db.query(TpPlanEntry.id)
            .join(TpMonthlyPlan, TpMonthlyPlan.id == TpPlanEntry.plan_id)
            .filter(TpMonthlyPlan.employee_id == user_id, TpMonthlyPlan.status == "APPROVED",
                    TpMonthlyPlan.is_deleted == False, TpPlanEntry.work_date == day)  # noqa: E712
            .first()
        )
        return entry[0] if entry else None

    def create(self, payload: DeviationCreateRequest, user: User) -> DeviationResponse:
        lock_user(self.db, user.id)  # one open deviation per day even under parallel requests
        if not (payload.territory_id or payload.city_id or payload.area_id):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "Choose at least a route, city or area for the deviation."
            )
        for model, value, label in (
            (Territory, payload.territory_id, "route"),
            (City, payload.city_id, "city"),
            (Area, payload.area_id, "area"),
        ):
            if value is not None and self.db.get(model, value) is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Unknown {label}.")
        dup = (
            self._query()
            .filter(
                RouteDeviation.user_id == user.id,
                RouteDeviation.deviation_date == payload.deviation_date,
                RouteDeviation.status.in_(("SUBMITTED", "APPROVED")),
            )
            .first()
        )
        if dup:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"A deviation for {payload.deviation_date.isoformat()} is already {dup.status.lower()}.",
            )
        row = RouteDeviation(
            user_id=user.id,
            deviation_date=payload.deviation_date,
            territory_id=payload.territory_id,
            city_id=payload.city_id,
            area_id=payload.area_id,
            reason=(payload.reason or "").strip() or None,
            status="SUBMITTED",
            created_by=user.id,
            plan_entry_id=self._plan_entry_id(user.id, payload.deviation_date),
        )
        self.db.add(row)
        AuditService.record(
            self.db, user_id=user.id, module="DEVIATION", action="CREATE",
            entity_type="RouteDeviation", entity_id="new",
            summary=f"Requested route deviation for {payload.deviation_date.isoformat()}", channel="MOBILE",
        )
        self.db.commit()
        return self._to_response(self._query().filter(RouteDeviation.id == row.id).one())

    def list(self, user: User, status_filter: str | None, limit: int, offset: int) -> list[DeviationResponse]:
        q = self._query()
        ids = visible_user_ids(self.db, user)
        if ids is not None:
            q = q.filter(RouteDeviation.user_id.in_(ids))
        if status_filter:
            q = q.filter(RouteDeviation.status == status_filter.upper().strip())
        rows = q.order_by(RouteDeviation.deviation_date.desc(), RouteDeviation.id.desc()).offset(offset).limit(limit).all()
        return [self._to_response(r) for r in rows]

    def decide(self, deviation_id: int, decision: str, user: User, remarks: str | None) -> DeviationResponse:
        if self._role(user) not in (*ADMIN_CODES, "MANAGER"):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You are not permitted to decide deviations.")
        lock_row(self.db, RouteDeviation, deviation_id)  # a request can be decided only once
        row = self._query().filter(RouteDeviation.id == deviation_id).first()
        if not row or not can_view_user(self.db, user, row.user_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Deviation not found.")
        if row.user_id != user.id and not can_decide_for_user(self.db, user, row.user_id):
            # visible to a senior manager, but only the employee's direct Manager (or Admin) decides it
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the employee's direct Manager or an Admin can decide this.")
        if row.user_id == user.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You cannot decide your own deviation.")
        if row.status != "SUBMITTED":
            raise HTTPException(status.HTTP_409_CONFLICT, f"Only submitted deviations can be decided; this one is {row.status}.")
        note = (remarks or "").strip() or None
        if decision == "REJECTED" and not note:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Give a reason when rejecting.")
        row.status = decision
        row.decided_by_id = user.id
        row.decided_at = datetime.now(UTC)
        row.decision_remarks = note
        row.updated_by = user.id
        AuditService.record(
            self.db, user_id=user.id, module="DEVIATION", action=decision,
            entity_type="RouteDeviation", entity_id=str(row.id),
            summary=f"Marked route deviation #{row.id} as {decision}", channel="WEB",
        )
        self.db.commit()
        return self._to_response(self._query().filter(RouteDeviation.id == row.id).one())
