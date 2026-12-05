"""Pydantic schemas for Meetings Workflow."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class MeetingResponse(BaseModel):
    """Single meeting response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    agenda: str
    meeting_type: str
    start_date: datetime
    end_date: datetime
    created_by_id: int
    created_by_name: str | None = None
    organiser_id: int
    organiser_name: str | None = None
    location: str | None = None
    status: str
    remarks: str | None = None
    details: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class MeetingCreateRequest(BaseModel):
    """Payload to create a meeting (Draft or Applied)."""

    agenda: str = Field(..., max_length=255)
    meeting_type: str = Field(default="CYCLE_MEETING", max_length=50)
    start_date: datetime
    end_date: datetime
    organiser_id: int | None = None
    location: str | None = Field(default=None, max_length=255)
    remarks: str | None = None
    details: dict[str, Any] | None = None
    status: str = Field(default="DRAFT", description="DRAFT or APPLIED")


class MeetingSummaryResponse(BaseModel):
    """3-Tile workflow summary counts for meetings."""

    drafts: int
    applied: int
    received: int
    total: int


class MeetingFieldDef(BaseModel):
    """One type-specific input on a meeting form."""

    key: str
    label: str
    kind: str
    required: bool
    max_length: int
    min_value: int | None = None
    max_value: int | None = None
    placeholder: str | None = None


class MeetingTypeInfo(BaseModel):
    """A meeting type, its form fields and whether the caller may create it."""

    value: str
    label: str
    can_create: bool
    fields: list[MeetingFieldDef]
