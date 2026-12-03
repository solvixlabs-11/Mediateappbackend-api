"""Pydantic schemas for the Complete Individual MR Activity Report."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class MrActivityEmployeeOption(BaseModel):
    """Scoped MR option for the Individual MR Activity Report selector."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    employee_code: str
    territory_name: str = "Not Assigned"
    role_code: str = "MR"


class MrActivityReportHeader(BaseModel):
    """Report metadata header identifying the MR and selected window."""

    employee_id: int
    mr_name: str
    employee_code: str
    territory_name: str
    from_date: date
    to_date: date
    generated_at: str


class MrActivitySummaryCards(BaseModel):
    """All 15 authoritative KPIs for the Individual MR Activity Report."""

    total_doctor_visits: int = 0
    new_doctor_visits: int = 0
    doctor_call_average: float = 0.0
    doctor_call_average_target: int = 8

    total_chemist_visits: int = 0
    new_chemist_visits: int = 0
    chemist_call_average: float = 0.0
    chemist_call_average_target: int = 8

    total_stockist_visits: int = 0
    new_stockist_visits: int = 0
    stockist_call_average: float = 0.0
    stockist_call_average_target: int = 8

    missing_doctor_count: int = 0
    punch_in_time: str = "Not Available"
    first_call_time: str = "Not Available"
    last_call_time: str = "Not Available"
    punch_out_time: str = "Not Available"
    total_working_duration_minutes: int | None = None
    total_working_duration: str = "Not Available"


class MrActivityVisitItem(BaseModel):
    """Detailed individual visit row for Doctor, Chemist, or Stockist sections."""

    id: int
    customer_id: int | None = None
    customer_code: str = "Not Available"
    customer_name: str
    customer_type: str
    speciality_or_contact: str = "Not Available"
    visit_date: date
    visit_time: str
    call_purpose: str = "Not Available"
    visit_type: str = "INDEPENDENT"
    remarks: str = "Not Available"
    latitude: float | None = None
    longitude: float | None = None
    gps_coordinates: str = "Not Available"
    gps_address: str = "Not Available"
    is_geofence_verified: bool = False
    geofence_status: str = "UNVERIFIED"
    visit_status: str = "SUBMITTED"
    review_status: str = "Not Reviewed"


class MrActivityNewCustomerItem(BaseModel):
    """Newly enrolled customer created by the MR within the selected date range."""

    id: int
    code: str = "Not Available"
    name: str
    customer_type: str
    created_date: date
    area_name: str = "Not Available"
    city_name: str = "Not Available"
    approval_status: str = "APPROVED"
    address: str = "Not Available"


class MrActivityAttendanceItem(BaseModel):
    """Detailed daily attendance row for the selected MR."""

    id: int
    attendance_date: date
    punch_in_time: str = "Not Available"
    punch_in_location: str = "Not Available"
    punch_in_gps: str = "Not Available"
    punch_in_latitude: float | None = None
    punch_in_longitude: float | None = None
    punch_out_time: str = "Not Available"
    punch_out_location: str = "Not Available"
    punch_out_gps: str = "Not Available"
    punch_out_latitude: float | None = None
    punch_out_longitude: float | None = None
    working_duration_minutes: int | None = None
    working_duration: str = "Not Available"
    attendance_status: str = "PRESENT"
    verification_status: str = "Verified GPS"
    review_status: str = "Not Reviewed"


class MrActivityDailySummaryItem(BaseModel):
    """Date-wise rollup row across visits and attendance."""

    date: date
    punch_in_time: str = "Not Available"
    first_call_time: str = "Not Available"
    doctor_visits: int = 0
    chemist_visits: int = 0
    stockist_visits: int = 0
    total_visits: int = 0
    last_call_time: str = "Not Available"
    punch_out_time: str = "Not Available"
    working_duration: str = "Not Available"


class MrActivityMissingDoctorItem(BaseModel):
    """Uncovered doctor in the MR's assigned territories during the date range."""

    id: int
    code: str = "Not Available"
    doctor_name: str
    speciality: str = "Not Available"
    category: str = "Not Available"
    area_name: str = "Not Available"
    last_visit_date: str = "Never Visited"
    days_since_last_visit: int | None = None
    status: str = "UNCOVERED"


class MrActivityReportResponse(BaseModel):
    """Full Individual MR Activity Report payload."""

    header: MrActivityReportHeader
    summary: MrActivitySummaryCards
    doctor_visits: list[MrActivityVisitItem] = Field(default_factory=list)
    new_doctors: list[MrActivityNewCustomerItem] = Field(default_factory=list)
    chemist_visits: list[MrActivityVisitItem] = Field(default_factory=list)
    new_chemists: list[MrActivityNewCustomerItem] = Field(default_factory=list)
    stockist_visits: list[MrActivityVisitItem] = Field(default_factory=list)
    new_stockists: list[MrActivityNewCustomerItem] = Field(default_factory=list)
    attendance_records: list[MrActivityAttendanceItem] = Field(default_factory=list)
    daily_summary: list[MrActivityDailySummaryItem] = Field(default_factory=list)
    missing_doctors: list[MrActivityMissingDoctorItem] = Field(default_factory=list)
