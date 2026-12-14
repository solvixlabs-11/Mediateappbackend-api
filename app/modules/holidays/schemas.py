"""Holiday Master request/response shapes."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

HolidayType = Literal["NATIONAL", "GAZETTED", "STATE", "COMPANY", "OPTIONAL"]


class HolidayIn(BaseModel):
    holiday_date: date
    name: str = Field(min_length=2, max_length=100)
    holiday_type: HolidayType = "NATIONAL"
    state_id: int | None = Field(default=None, description="NULL = applies in every state")
    remarks: str | None = Field(default=None, max_length=255)


class HolidayOut(BaseModel):
    id: int
    holiday_date: date
    name: str
    holiday_type: str
    state_id: int | None = None
    state_name: str | None = None
    remarks: str | None = None
    is_active: bool


class HolidayTypeOption(BaseModel):
    """One holiday type for pickers (a plain list so generic option loaders can read it)."""

    code: str
    name: str
