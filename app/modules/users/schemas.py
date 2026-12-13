from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.common.validators import (
    normalize_reg_code,
    require_non_blank,
    validate_indian_mobile,
    validate_non_negative,
    validate_pan,
    validate_pincode,
)


class RoleResponse(BaseModel):
    """Role summary response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str | None = None


class RoleCreate(BaseModel):
    """Payload to create a new role."""

    name: str = Field(..., min_length=2, max_length=100)
    code: str | None = Field(default=None, max_length=50)
    description: str | None = Field(default=None, max_length=255)


class RoleUpdate(BaseModel):
    """Payload to update an existing role."""

    name: str | None = Field(default=None, min_length=2, max_length=100)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None


class LiveTrackingCoordinates(BaseModel):
    """Latitude and Longitude GPS pair."""

    latitude: float
    longitude: float


class LiveTrackingItem(BaseModel):
    """Last known real location of an MR (from today's attendance punch). Never synthesised."""

    id: int
    name: str
    hq: str
    avatar_url: str | None = None
    status: str  # PUNCHED IN | PUNCHED OUT | NOT PUNCHED IN
    address: str | None = None
    coordinates: LiveTrackingCoordinates | None = None  # null => "Location unavailable"
    location_status: Literal["AVAILABLE", "UNAVAILABLE"] = "UNAVAILABLE"
    source: Literal["ATTENDANCE_IN", "ATTENDANCE_OUT"] | None = None
    accuracy_m: float | None = None
    last_updated: str = "Location unavailable"  # display text in IST, kept for older clients
    last_updated_at: datetime | None = None  # UTC instant of the real GPS punch
    route_history: list[LiveTrackingCoordinates] = []  # real punch points of today only


class ManagerSummary(BaseModel):
    """Manager summary response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: str
    phone: str | None = None


class UserResponse(BaseModel):
    """Comprehensive user account response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    employee_code: str | None = None
    reg_code: str | None = None
    territory_name: str | None = None
    hq_name: str | None = None
    city_name: str | None = None
    state_name: str | None = None
    phone: str | None = None
    role_id: int
    role: RoleResponse
    is_active: bool
    force_password_change: bool
    failed_login_attempts: int
    locked_until: datetime | None = None
    last_login_at: datetime | None = None
    profile_picture_file_id: int | None = None
    profile_picture_url: str | None = None
    current_manager: ManagerSummary | None = None
    designation: str | None = None
    designation_id: int | None = None
    hierarchy_territory: str | None = None
    designation_status: str | None = None
    resignation_date: str | None = None
    profile: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime


class UserListResponse(BaseModel):
    """Paginated list of users."""

    items: list[UserResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class UserCreate(BaseModel):
    """Create new user account."""

    email: EmailStr | None = None
    full_name: str = Field(min_length=2, max_length=100)
    phone: str | None = Field(default=None, max_length=20)
    role_code: str = Field(default="MR", description="Role code: ADMIN, MANAGER, or MR")
    manager_id: int | None = Field(
        default=None, description="Assigned Manager ID if creating an MR"
    )

    # Extended Employee Profile fields (from 3-tab UI)
    reg_code: str | None = Field(
        default=None, description="Registration Code (MED01...), the sign-in ID. Next free code when omitted."
    )
    login_enabled: bool = True
    dob: str | None = None
    doj: str | None = None
    delay_days: int = 0
    alt_phone: str | None = None
    aadhar_no: str | None = None
    pan_no: str | None = None
    driving_license: str | None = None
    uan_no: str | None = None
    esic_no: str | None = None
    contact_person_name: str | None = None

    # Address
    address_line1: str | None = None
    address_line2: str | None = None
    address_line3: str | None = None
    area_name: str | None = None
    pincode: str | None = None
    city: str | None = None
    district: str | None = None
    state_code: str | None = None
    state: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    # Bank & Allowance
    bank_account_no: str | None = None
    bank_beneficiary_name: str | None = None
    bank_branch: str | None = None
    hq_allowance: float | None = 0.0
    ex_allowance: float | None = 0.0
    os_allowance: float | None = 0.0
    salary: float | None = 0.0
    mobile_exp: float | None = 0.0
    internet_exp: float | None = 0.0
    per_km_rate: float | None = 0.0
    minimum_km: float | None = 0.0

    @field_validator("full_name", mode="before")
    @classmethod
    def validate_full_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Full name")

    @field_validator("reg_code", mode="before")
    @classmethod
    def check_reg_code(cls, v: Any) -> str | None:
        return normalize_reg_code(str(v) if v is not None else None)

    @field_validator("phone", mode="before")
    @classmethod
    def validate_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Mobile number")

    @field_validator("alt_phone", mode="before")
    @classmethod
    def validate_alt_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Alternate mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)

    @field_validator("pan_no", mode="before")
    @classmethod
    def check_pan(cls, v: Any) -> str | None:
        return validate_pan(v)

    @field_validator(
        "delay_days",
        "hq_allowance",
        "ex_allowance",
        "os_allowance",
        "salary",
        "mobile_exp",
        "internet_exp",
        "per_km_rate",
        "minimum_km",
    )
    @classmethod
    def check_non_negative_numbers(cls, v: Any) -> Any:
        return validate_non_negative(v, "Numeric field")


class UserUpdate(BaseModel):
    """Update user account attributes."""

    full_name: str | None = Field(default=None, min_length=2, max_length=100)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=20)
    role_code: str | None = None
    manager_id: int | None = None
    profile_picture_file_id: int | None = None

    # Extended Employee Profile fields
    reg_code: str | None = None
    login_enabled: bool | None = None
    dob: str | None = None
    doj: str | None = None
    delay_days: int | None = None
    alt_phone: str | None = None
    aadhar_no: str | None = None
    pan_no: str | None = None
    driving_license: str | None = None
    uan_no: str | None = None
    esic_no: str | None = None
    contact_person_name: str | None = None

    # Address
    address_line1: str | None = None
    address_line2: str | None = None
    address_line3: str | None = None
    area_name: str | None = None
    pincode: str | None = None
    city: str | None = None
    district: str | None = None
    state_code: str | None = None
    state: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    # Bank & Allowance
    bank_account_no: str | None = None
    bank_beneficiary_name: str | None = None
    bank_branch: str | None = None
    hq_allowance: float | None = None
    ex_allowance: float | None = None
    os_allowance: float | None = None
    salary: float | None = None
    mobile_exp: float | None = None
    internet_exp: float | None = None
    per_km_rate: float | None = None
    minimum_km: float | None = None

    @field_validator("full_name", mode="before")
    @classmethod
    def check_optional_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Full name")

    @field_validator("reg_code", mode="before")
    @classmethod
    def check_reg_code(cls, v: Any) -> str | None:
        return normalize_reg_code(str(v) if v is not None else None)

    @field_validator("phone", mode="before")
    @classmethod
    def validate_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Mobile number")

    @field_validator("alt_phone", mode="before")
    @classmethod
    def validate_alt_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Alternate mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)

    @field_validator("pan_no", mode="before")
    @classmethod
    def check_pan(cls, v: Any) -> str | None:
        return validate_pan(v)

    @field_validator(
        "delay_days",
        "hq_allowance",
        "ex_allowance",
        "os_allowance",
        "salary",
        "mobile_exp",
        "internet_exp",
        "per_km_rate",
        "minimum_km",
    )
    @classmethod
    def check_non_negative_numbers(cls, v: Any) -> Any:
        return validate_non_negative(v, "Numeric field")


class LoginMappingIssue(BaseModel):
    """A Registration Code / mobile mapping that blocks or endangers sign-in."""

    user_id: int
    full_name: str
    reg_code: str | None = None
    role: str
    is_active: bool
    login_enabled: bool
    issue: Literal[
        "MISSING_REG_CODE",
        "INVALID_REG_CODE",
        "DUPLICATE_REG_CODE",
        "MISSING_MOBILE",
        "INVALID_MOBILE",
        "DUPLICATE_MOBILE",
    ]
    detail: str


class NextRegCodeResponse(BaseModel):
    """Next free Registration Code in the MED sequence."""

    reg_code: str


class UserStatusUpdate(BaseModel):
    """Activate or deactivate user account."""

    is_active: bool
    reason: str | None = Field(default=None, max_length=255)


class AssignManagerRequest(BaseModel):
    """Request to assign or reassign an MR to a Manager."""

    manager_id: int


class ManagerMRAssignmentResponse(BaseModel):
    """Historical or active assignment record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    manager_id: int
    manager_name: str
    mr_id: int
    mr_name: str
    assigned_at: datetime
    unassigned_at: datetime | None = None
    is_active: bool


class ProfileUpdateRequest(BaseModel):
    """Self-service profile update request."""

    full_name: str | None = Field(default=None, min_length=2, max_length=100)
    phone: str | None = Field(default=None, max_length=20)
    profile_picture_file_id: int | None = None

    @field_validator("full_name", mode="before")
    @classmethod
    def check_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Full name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Mobile number")


class UserSummaryResponse(BaseModel):
    """Employee Subscriptions summary response."""

    total_subscriptions: int
    pending_subscriptions: int
    active_subscriptions: int


class ForceLogoutResponse(BaseModel):
    """Result of terminating user sessions."""

    success: bool
    message: str
    user_id: int
