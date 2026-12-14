"""Schemas for employee area assignments."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AreaRef(BaseModel):
    """An area with its full State -> District -> City hierarchy (district is optional until cities are linked)."""

    id: int
    name: str
    pincode: str | None = None
    city_id: int
    city: str
    district_id: int | None = None
    district: str | None = None
    state_id: int
    state: str


class AreaAssignmentCreate(BaseModel):
    employee_id: int
    area_ids: list[int] = Field(min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=500)


class AreaAssignmentClose(BaseModel):
    notes: str | None = Field(default=None, max_length=500)


class AreaAssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    employee_id: int
    employee_name: str | None = None
    employee_code: str | None = None
    employee_role: str | None = None
    area: AreaRef | None = None
    is_active: bool
    assigned_at: datetime
    assigned_by: int
    assigned_by_name: str | None = None
    unassigned_at: datetime | None = None
    unassigned_by: int | None = None
    unassigned_by_name: str | None = None
    notes: str | None = None


class AreaAssignmentItemResult(BaseModel):
    area_id: int
    status: Literal["ASSIGNED", "ALREADY_ASSIGNED", "REJECTED"]
    assignment_id: int | None = None
    reason: str | None = None


class AreaAssignmentCreateResult(BaseModel):
    employee_id: int
    results: list[AreaAssignmentItemResult]


class AreaAssignmentGap(BaseModel):
    employee_id: int
    employee_name: str
    employee_code: str | None = None
    role: str
