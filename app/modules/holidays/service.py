"""Holiday Master rules: everyone reads, only Admin creates, edits or removes (soft delete)."""

from __future__ import annotations

from datetime import date

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.visibility import ADMIN_CODES
from app.modules.audit.service import AuditService
from app.modules.holidays.models import HOLIDAY_TYPES, Holiday
from app.modules.holidays.schemas import HolidayIn, HolidayOut
from app.modules.masters.models import State
from app.modules.users.models import User


class HolidayService:
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def _require_admin(user: User) -> None:
        if (user.role.code if user.role else "") not in ADMIN_CODES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an Admin can maintain the Holiday Master.")

    def _out(self, h: Holiday) -> HolidayOut:
        state = self.db.get(State, h.state_id) if h.state_id else None
        return HolidayOut(
            id=h.id, holiday_date=h.holiday_date, name=h.name, holiday_type=h.holiday_type, state_id=h.state_id,
            state_name=state.name if state else None, remarks=h.remarks, is_active=bool(h.is_active),
        )

    def _get(self, holiday_id: int) -> Holiday:
        row = self.db.get(Holiday, holiday_id)
        if row is None or row.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Holiday not found.")
        return row

    def types(self) -> list[str]:
        return list(HOLIDAY_TYPES)

    def list(self, year: int | None, month: int | None, state_id: int | None) -> list[HolidayOut]:
        q = self.db.query(Holiday).filter(Holiday.is_deleted == False, Holiday.is_active == True)  # noqa: E712
        if year:
            start = date(year, month or 1, 1)
            end = date(year + 1, 1, 1) if not month or month == 12 else date(year, month + 1, 1)
            q = q.filter(Holiday.holiday_date >= start, Holiday.holiday_date < end)
        if state_id:
            q = q.filter((Holiday.state_id == state_id) | (Holiday.state_id.is_(None)))
        return [self._out(h) for h in q.order_by(Holiday.holiday_date, Holiday.name)]

    def _validate(self, payload: HolidayIn, exclude_id: int | None = None) -> None:
        if payload.state_id is not None and self.db.get(State, payload.state_id) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Unknown state.")
        if payload.holiday_type == "STATE" and payload.state_id is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose the state for a state holiday.")
        dup = self.db.query(Holiday).filter(
            Holiday.holiday_date == payload.holiday_date, Holiday.is_deleted == False,  # noqa: E712
            (Holiday.state_id == payload.state_id) if payload.state_id else Holiday.state_id.is_(None),
        )
        if exclude_id is not None:
            dup = dup.filter(Holiday.id != exclude_id)
        if dup.first() is not None:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                f"A holiday on {payload.holiday_date.isoformat()} already exists for this state.")

    def create(self, user: User, payload: HolidayIn) -> HolidayOut:
        self._require_admin(user)
        self._validate(payload)
        row = Holiday(
            holiday_date=payload.holiday_date, name=payload.name.strip(), holiday_type=payload.holiday_type,
            state_id=payload.state_id, remarks=(payload.remarks or "").strip() or None, created_by=user.id,
        )
        self.db.add(row)
        self.db.flush()
        AuditService.record(self.db, user_id=user.id, module="HOLIDAY", action="CREATE", entity_type="Holiday",
                            entity_id=str(row.id), summary=f"Added holiday {row.name} on {row.holiday_date}")
        self.db.commit()
        return self._out(row)

    def update(self, user: User, holiday_id: int, payload: HolidayIn) -> HolidayOut:
        self._require_admin(user)
        row = self._get(holiday_id)
        self._validate(payload, exclude_id=row.id)
        row.holiday_date, row.name, row.holiday_type = payload.holiday_date, payload.name.strip(), payload.holiday_type
        row.state_id, row.remarks, row.updated_by = payload.state_id, (payload.remarks or "").strip() or None, user.id
        AuditService.record(self.db, user_id=user.id, module="HOLIDAY", action="UPDATE", entity_type="Holiday",
                            entity_id=str(row.id), summary=f"Changed holiday {row.name} on {row.holiday_date}")
        self.db.commit()
        return self._out(row)

    def delete(self, user: User, holiday_id: int) -> None:
        self._require_admin(user)
        row = self._get(holiday_id)
        row.is_deleted, row.is_active, row.updated_by = True, False, user.id
        AuditService.record(self.db, user_id=user.id, module="HOLIDAY", action="DELETE", entity_type="Holiday",
                            entity_id=str(row.id), summary=f"Removed holiday {row.name} on {row.holiday_date}")
        self.db.commit()
