"""Schemas for the monthly Tour Plan API."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.employee_areas.schemas import AreaRef

DayType = Literal["WORKING", "WEEKLY_OFF", "HOLIDAY", "LEAVE", "MEETING"]
PlanStatus = Literal["NOT_CREATED", "DRAFT", "SUBMITTED", "APPROVED", "REJECTED", "RETURNED"]
RequestStatus = Literal["PENDING", "APPROVED", "REJECTED", "WITHDRAWN"]
AreaKind = Literal["ASSIGNED", "REQUEST_PENDING", "REQUEST_APPROVED", "REQUEST_REJECTED", "REQUEST_WITHDRAWN"]


class TourPlanPersonRef(BaseModel):
    id: int
    name: str
    code: str | None = None
    role: str | None = None


# ----------------------------------------------------------------------------------- requests
class EntryInput(BaseModel):
    """One plan day. A working day has one or more areas (assigned areas and/or new-area requests) and zero or more
    Working With people. The single ``area_id`` / ``area_request_id`` / ``working_with_user_id`` fields are still
    accepted (older clients); they are merged with the lists, in front of them."""

    work_date: date
    day_type: DayType = "WORKING"
    area_id: int | None = None
    area_request_id: int | None = None
    working_with_user_id: int | None = None
    area_ids: list[int] = Field(default_factory=list, max_length=10)
    area_request_ids: list[int] = Field(default_factory=list, max_length=10)
    working_with_user_ids: list[int] = Field(default_factory=list, max_length=10)
    remarks: str | None = Field(default=None, max_length=255)

    def all_area_ids(self) -> list[int]:
        return list(dict.fromkeys([*([self.area_id] if self.area_id else []), *self.area_ids]))

    def all_request_ids(self) -> list[int]:
        return list(dict.fromkeys([*([self.area_request_id] if self.area_request_id else []), *self.area_request_ids]))

    def all_working_with(self) -> list[int]:
        return list(dict.fromkeys(
            [*([self.working_with_user_id] if self.working_with_user_id else []), *self.working_with_user_ids]))


class PlanSave(BaseModel):
    """Full month: dates not listed are removed from the draft."""

    entries: list[EntryInput] = Field(default_factory=list, max_length=31)
    # Optimistic concurrency: when given, the save is refused (409) if the plan changed since it was loaded.
    row_version: int | None = Field(default=None, ge=1)


class TourPlanDecision(BaseModel):
    remarks: str | None = Field(default=None, max_length=500)


class TourPlanReason(BaseModel):
    """A mandatory reason (return for correction, reopen)."""

    remarks: str = Field(min_length=3, max_length=500)


class AreaRequestCreate(BaseModel):
    year: int = Field(ge=2020, le=2100)
    month: int = Field(ge=1, le=12)
    planned_date: date
    reason: str = Field(min_length=3, max_length=500)
    # an existing master area that is simply not assigned to me ...
    area_id: int | None = None
    # ... or a location that is not in the master data at all
    state_id: int | None = None
    district_id: int | None = None
    city_id: int | None = None
    requested_area_name: str | None = Field(default=None, max_length=100)

    @field_validator("requested_area_name")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() or None if v else None


class AreaRequestDecision(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    remarks: str | None = Field(default=None, max_length=500)
    area_id: int | None = Field(default=None, description="Master area to link when approving a name-only request")
    create_area: bool = Field(
        default=False,
        description="Approving a name-only request that has no master match: add it to the Areas master "
                    "(requested name, under the requested city) and link it",
    )
    assign_to_employee: bool = Field(
        default=False, description="Also assign the area to the employee now (an explicit Admin action)"
    )


class ChangeRequestCreate(BaseModel):
    to_area_id: int
    # Which of the day's areas to replace; may be left out when the day has only one area.
    from_area_id: int | None = None
    reason: str = Field(min_length=3, max_length=500)


class CutoffOverride(BaseModel):
    remarks: str = Field(min_length=3, max_length=500)


class ChangeRequestDecision(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    remarks: str | None = Field(default=None, max_length=500)


# ----------------------------------------------------------------------------------- responses
class EntryAreaOut(BaseModel):
    area: AreaRef | None = None
    area_kind: AreaKind | None = None
    area_request_id: int | None = None
    area_request_status: RequestStatus | None = None
    requested_area_name: str | None = None


class EntryOut(BaseModel):
    """``area`` / ``area_kind`` / ``working_with`` describe the day's FIRST area and person (older clients);
    ``areas`` and ``working_with_people`` are the full lists."""

    id: int
    work_date: date
    day_type: DayType
    area: AreaRef | None = None
    area_kind: AreaKind | None = None
    area_request_id: int | None = None
    area_request_status: RequestStatus | None = None
    requested_area_name: str | None = None
    working_with: TourPlanPersonRef | None = None
    areas: list[EntryAreaOut] = Field(default_factory=list)
    working_with_people: list[TourPlanPersonRef] = Field(default_factory=list)
    remarks: str | None = None
    pending_change_request_id: int | None = None
    deviations: int = 0


class AreaRequestOut(BaseModel):
    id: int
    plan_id: int
    employee: TourPlanPersonRef
    manager: TourPlanPersonRef | None = None
    planned_date: date
    plan_year: int | None = None
    plan_month: int | None = None
    area: AreaRef | None = None
    state_id: int
    state: str | None = None
    district_id: int | None = None
    district: str | None = None
    city_id: int | None = None
    city: str | None = None
    requested_area_name: str | None = None
    reason: str
    status: RequestStatus
    created_at: datetime
    decided_by: TourPlanPersonRef | None = None
    decided_at: datetime | None = None
    decision_remarks: str | None = None
    resolved_assignment_id: int | None = None
    employee_has_area: bool = False


class ChangeRequestOut(BaseModel):
    id: int
    entry_id: int
    plan_id: int | None = None
    work_date: date | None = None
    employee: TourPlanPersonRef
    from_area: AreaRef | None = None
    to_area: AreaRef | None = None
    reason: str
    status: RequestStatus
    created_at: datetime
    decided_by: TourPlanPersonRef | None = None
    decided_at: datetime | None = None
    decision_remarks: str | None = None
    can_decide: bool = False


class PlanSummary(BaseModel):
    id: int | None = None
    employee: TourPlanPersonRef
    owner_role: str
    year: int
    month: int
    status: PlanStatus
    reviewer: TourPlanPersonRef | None = None
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: TourPlanPersonRef | None = None
    decision_remarks: str | None = None
    submission_count: int = 0
    entry_count: int = 0
    working_days: int = 0
    pending_area_requests: int = 0
    weekly_offs: int = 0
    holidays: int = 0
    leaves: int = 0
    meetings: int = 0
    can_decide: bool = False
    can_return: bool = False
    can_reopen: bool = False
    can_admin_edit: bool = False
    created_by: TourPlanPersonRef | None = None
    updated_by: TourPlanPersonRef | None = None
    updated_at: datetime | None = None


class PlanOut(PlanSummary):
    entries: list[EntryOut] = Field(default_factory=list)
    area_requests: list[AreaRequestOut] = Field(default_factory=list)
    can_edit: bool = False
    row_version: int = 1
    # who the owner may choose as Working With (MR: own Manager and team-mates; Manager: own team's MRs)
    working_with_options: list[TourPlanPersonRef] = Field(default_factory=list)
    # submission cutoff (setting tour_plan.submission_cutoff_day; None = no cutoff)
    submission_deadline: date | None = None
    cutoff_passed: bool = False
    cutoff_override: bool = False
    cutoff_override_reason: str | None = None
    can_override_cutoff: bool = False


class PrefillDay(BaseModel):
    work_date: date
    day_type: DayType
    source: Literal["HOLIDAY", "WEEKLY_OFF", "LEAVE", "MEETING"]
    label: str


class PrefillOut(BaseModel):
    """Suggested non-working days for a month. Nothing is saved: the client merges them into the draft."""

    year: int
    month: int
    days: list[PrefillDay]


class PlanList(BaseModel):
    items: list[PlanSummary]
    total: int


class HistoryOut(BaseModel):
    id: int
    action: str
    from_status: str | None = None
    to_status: str | None = None
    actor: TourPlanPersonRef | None = None
    occurred_at: datetime
    remarks: str | None = None
    entry_id: int | None = None
    area_request_id: int | None = None
    change_request_id: int | None = None
    detail: dict | None = None


class ReviewerOut(BaseModel):
    required: bool
    manager: TourPlanPersonRef | None = None
    message: str | None = None


class MyAreasOut(BaseModel):
    employee: TourPlanPersonRef
    areas: list[AreaRef]


class VisitRejectionOut(BaseModel):
    id: int
    employee: TourPlanPersonRef
    activity_date: date
    customer_type: str | None = None
    customer_id: int | None = None
    customer_name: str | None = None
    reason_code: str
    occurred_at: datetime
    plan_entry_id: int | None = None


class PlanSummaryStats(BaseModel):
    """Real counts for the dashboard (within the caller's visibility)."""

    mr_plans: int = 0
    manager_plans: int = 0
    draft: int = 0
    submitted: int = 0
    approved: int = 0
    returned: int = 0
    rejected: int = 0
    pending_area_requests: int = 0
    pending_change_requests: int = 0


class PlanHistoryRow(HistoryOut):
    plan_id: int
    employee: TourPlanPersonRef | None = None
    year: int
    month: int


class PlanHistoryList(BaseModel):
    items: list[PlanHistoryRow]
    total: int
