"""Holiday Master REST endpoints. Read for every signed-in user; changes for Admin only."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.holidays.schemas import HolidayIn, HolidayOut, HolidayTypeOption
from app.modules.holidays.service import HolidayService
from app.modules.users.models import User

router = APIRouter(prefix="/holidays", tags=["Holidays"])


@router.get("", response_model=list[HolidayOut], summary="List holidays (national ones plus the given state's)")
def list_holidays(
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    state_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[HolidayOut]:
    return HolidayService(db).list(year, month, state_id)


@router.get("/types", response_model=list[HolidayTypeOption], summary="Holiday types for pickers")
def holiday_types(
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> list[HolidayTypeOption]:
    return [HolidayTypeOption(code=t, name=t.title()) for t in HolidayService(db).types()]


@router.post("", response_model=HolidayOut, status_code=status.HTTP_201_CREATED, summary="Add a holiday (Admin)")
def create_holiday(
    payload: HolidayIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> HolidayOut:
    return HolidayService(db).create(current_user, payload)


@router.put("/{holiday_id}", response_model=HolidayOut, summary="Change a holiday (Admin)")
def update_holiday(
    holiday_id: int, payload: HolidayIn, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> HolidayOut:
    return HolidayService(db).update(current_user, holiday_id, payload)


@router.delete("/{holiday_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove a holiday (Admin)")
def delete_holiday(
    holiday_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
) -> Response:
    HolidayService(db).delete(current_user, holiday_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
