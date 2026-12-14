"""Pydantic schemas for route deviations."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class DeviationCreateRequest(BaseModel):
    """MR submits a deviation for approval."""

    deviation_date: date
    territory_id: int | None = None
    city_id: int | None = None
    area_id: int | None = None
    reason: str | None = Field(default=None, max_length=1000)


class DeviationDecisionRequest(BaseModel):
    """Manager / admin decision note (required when rejecting)."""

    remarks: str | None = Field(default=None, max_length=1000)


class DeviationResponse(BaseModel):
    id: int
    user_id: int
    user_name: str | None = None
    deviation_date: date
    territory_id: int | None = None
    territory_name: str | None = None
    city_id: int | None = None
    city_name: str | None = None
    area_id: int | None = None
    area_name: str | None = None
    reason: str | None = None
    status: str
    decided_by_id: int | None = None
    decided_by_name: str | None = None
    decided_at: datetime | None = None
    decision_remarks: str | None = None
    created_at: datetime
    plan_entry_id: int | None = None  # the approved Tour Plan day this deviation departs from
