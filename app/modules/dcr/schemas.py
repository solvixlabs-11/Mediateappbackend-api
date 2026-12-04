"""Daily Call Report (DCR) and Planning Pydantic schemas."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# 1. Planned Visits (Feature 8)
class PlannedVisitCreate(BaseModel):
    """Payload to create a planned visit."""

    plan_date: date = Field(..., description="Target visit date")
    customer_type: str = Field(..., description="DOCTOR, CHEMIST, HOSPITAL, STOCKIST")
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    priority: str = Field(default="MEDIUM", description="HIGH, MEDIUM, LOW")
    visit_purpose: str | None = None
    notes: str | None = None
    client_uuid: str | None = Field(default=None, max_length=64)


class PlannedVisitUpdate(BaseModel):
    """Payload to update a planned visit."""

    priority: str | None = None
    visit_purpose: str | None = None
    status: str | None = None  # PLANNED, COMPLETED, MISSED, CANCELLED
    notes: str | None = None


class PlannedVisitResponse(BaseModel):
    """Planned visit details response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    plan_date: date
    customer_type: str
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    customer_name: str | None = None
    priority: str
    visit_purpose: str | None = None
    status: str
    notes: str | None = None
    client_uuid: str | None = None
    user_name: str | None = None
    employee_code: str | None = None
    created_at: datetime


# 2. Legacy product lines (READ ONLY).
# Products, samples and gifts are not part of Mediate MR. New submissions cannot create them; this response model
# only exposes lines stored on historical visits so old records stay retrievable.
class DcrProductDetailResponse(BaseModel):
    """Historical product line on an old visit (read only)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    product_name: str
    sample_quantity: int
    gift_quantity: int
    remarks: str | None = None


# 3. Post-Call Analysis (Feature 9)
class DcrPostCallAnalysisCreate(BaseModel):
    """Customer reaction and feedback."""

    call_outcome: str = Field(
        default="HIGHLY_INTERESTED",
        description="HIGHLY_INTERESTED, MODERATE, NOT_INTERESTED, BUSY_RESCHEDULED",
    )
    doctor_feedback: str | None = None
    prescription_commitment: str = Field(default="HIGH", description="HIGH, MEDIUM, LOW, NIL")
    next_visit_date: date | None = None
    follow_up_required: bool = False
    follow_up_notes: str | None = None


class DcrPostCallAnalysisResponse(BaseModel):
    """Post-call analysis response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    call_outcome: str
    doctor_feedback: str | None = None
    prescription_commitment: str
    next_visit_date: date | None = None
    follow_up_required: bool
    follow_up_notes: str | None = None
    created_at: datetime


# 4. DCR Visit (Feature 7)
class DcrVisitCreate(BaseModel):
    """Complete DCR submission payload with GPS and post-call feedback."""

    dcr_date: date = Field(..., description="Date of the visit")
    customer_type: str = Field(..., description="DOCTOR, CHEMIST, HOSPITAL, STOCKIST")
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    planned_visit_id: int | None = None

    visit_type: str = Field(
        default="INDEPENDENT",
        description="INDEPENDENT, JOINT_WITH_MANAGER, HOSPITAL_OPD",
    )
    call_purpose: Literal["GROUP", "REGULAR", "REMINDER"] | None = Field(
        default=None, description="Why the call was made: GROUP, REGULAR or REMINDER"
    )
    joint_manager_id: int | None = None
    call_time: datetime | None = None
    call_duration_minutes: int = Field(default=15, ge=1, le=480)

    # GPS coordinates
    latitude: float | None = None
    longitude: float | None = None
    location_accuracy: float | None = None
    is_mock_location: bool = False
    location_timestamp: datetime | None = Field(
        default=None, description="Time the GPS fix was taken on the device"
    )
    location_provider: str | None = Field(default=None, max_length=30)

    remarks: str | None = None

    post_call_analysis: DcrPostCallAnalysisCreate | None = None
    client_uuid: str | None = Field(default=None, max_length=64)

    @model_validator(mode="before")
    @classmethod
    def normalize_post_call(cls, data: Any) -> Any:
        if isinstance(data, dict):
            post_call = data.get("post_call")
            if post_call and not data.get("post_call_analysis"):
                outcome = post_call.get("outcome") or "HIGHLY_INTERESTED"
                if outcome == "INTERESTED":
                    outcome = "HIGHLY_INTERESTED"
                data["post_call_analysis"] = {
                    "call_outcome": outcome,
                    "doctor_feedback": post_call.get("doctor_feedback"),
                    "prescription_commitment": post_call.get("commitment_level") or "HIGH",
                    "follow_up_required": bool(post_call.get("follow_up_required")),
                    "follow_up_notes": post_call.get("follow_up_notes"),
                }
        return data


class DcrVisitResponse(BaseModel):
    """DCR visit response with calculated geofence status."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    dcr_date: date
    customer_type: str
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    customer_name: str | None = None
    owner_name: str | None = None
    city: str | None = None
    area: str | None = None
    address: str | None = None
    planned_visit_id: int | None = None
    visit_type: str
    call_purpose: str | None = None
    joint_manager_id: int | None = None
    call_time: datetime
    call_duration_minutes: int

    # Geofence server verification
    latitude: float | None = None
    longitude: float | None = None
    location_accuracy: float | None = None
    distance_to_customer_meters: float | None = None
    is_geofence_verified: bool
    geofence_radius_meters: float
    is_mock_location: bool

    remarks: str | None = None
    status: str
    client_uuid: str | None = None
    user_name: str | None = None
    employee_code: str | None = None
    created_at: datetime

    post_call_analysis: DcrPostCallAnalysisResponse | None = None
    # Historical, read-only: always empty for visits submitted after the removal.
    product_details: list[DcrProductDetailResponse] = []



# 4b. Last visit for one customer (Visit form "Last Visit Information")
class LastVisitResponse(BaseModel):
    """Most recent submitted/approved visit to one customer, within the caller's visibility scope.

    ``has_previous_visit`` is False (and every other field empty) when the customer was never visited by anyone the
    caller may see. Only data that is really stored is returned: the star rating is not stored by the backend, so
    the derived ``call_outcome`` is the only "response" indicator available.
    """

    has_previous_visit: bool
    visit_id: int | None = None
    customer_type: str | None = None
    customer_id: int | None = None
    dcr_date: date | None = None
    call_time: datetime | None = None
    status: str | None = None
    call_purpose: str | None = None
    remarks: str | None = None
    call_outcome: str | None = None
    is_geofence_verified: bool | None = None
    visited_by: str | None = None  # shown to Managers/Admins only; an MR always sees their own visits


# 5. Follow-ups (Feature 23)
class FollowUpCreate(BaseModel):
    """Payload to create customer follow-up."""

    customer_type: str = Field(..., description="DOCTOR, CHEMIST, HOSPITAL, STOCKIST")
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    dcr_visit_id: int | None = None
    due_date: date
    title: str = Field(..., max_length=150)
    notes: str | None = None
    priority: str = Field(default="MEDIUM", description="HIGH, MEDIUM, LOW")
    client_uuid: str | None = Field(default=None, max_length=64)


class FollowUpResponse(BaseModel):
    """Follow-up response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    customer_type: str
    doctor_id: int | None = None
    chemist_id: int | None = None
    hospital_id: int | None = None
    stockist_id: int | None = None
    customer_name: str | None = None
    dcr_visit_id: int | None = None
    due_date: date
    title: str
    notes: str | None = None
    priority: str
    status: str
    completed_at: datetime | None = None
    client_uuid: str | None = None
    user_name: str | None = None
    employee_code: str | None = None
    created_at: datetime


class DcrDailySummary(BaseModel):
    """Daily summary metrics for MR."""

    dcr_date: date
    total_calls: int
    doctor_calls: int
    chemist_calls: int
    hospital_calls: int
    stockist_calls: int
    geofence_verified_count: int
    planned_calls_count: int
    missed_calls_count: int
