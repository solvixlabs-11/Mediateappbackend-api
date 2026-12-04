"""Customer Pydantic schemas (Doctors, Hospitals, Chemists, Stockists)."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.common.validators import (
    require_non_blank,
    validate_indian_mobile,
    validate_landline_or_phone,
    validate_pincode,
)


class HospitalSummary(BaseModel):
    """Summary of hospital mapping for doctor."""

    model_config = ConfigDict(from_attributes=True)

    hospital_id: int
    hospital_name: str
    department: str | None = None
    visiting_hours: str | None = None
    is_primary: bool


class DoctorResponse(BaseModel):
    """Doctor details response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    full_name: str
    name: str | None = None
    area_name: str | None = None
    city_name: str | None = None
    qualification: str | None = None
    specialization: str | None = None
    category: str
    phone: str | None = None
    email: str | None = None
    clinic_name: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    date_of_birth: date | None = None
    anniversary_date: date | None = None
    is_active: bool
    hospitals: list[HospitalSummary] = []
    created_at: datetime


class DoctorCreate(BaseModel):
    """Payload to create a Doctor."""

    model_config = ConfigDict(extra="ignore")

    full_name: str = Field(..., max_length=150)
    qualification: str | None = Field(default=None, max_length=100)
    specialization: str | None = Field(default=None, max_length=100)
    category: str = Field(default="A", max_length=50)
    phone: str | None = Field(default=None, max_length=25)
    email: EmailStr | None = None
    clinic_name: str | None = Field(default=None, max_length=150)
    address: str | None = Field(default=None, max_length=255)
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = Field(default=None, max_length=10)
    latitude: float | None = None
    longitude: float | None = None
    date_of_birth: date | None = None
    anniversary_date: date | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("full_name") and data.get("name"):
                data["full_name"] = data["name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("date_of_birth") and data.get("dob"):
                data["date_of_birth"] = data["dob"]
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("full_name", mode="before")
    @classmethod
    def check_full_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Full name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Doctor mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


class DoctorUpdate(BaseModel):
    """Payload to update a Doctor."""

    model_config = ConfigDict(extra="ignore")

    full_name: str | None = Field(default=None, max_length=150)
    qualification: str | None = None
    specialization: str | None = None
    category: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    clinic_name: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    date_of_birth: date | None = None
    anniversary_date: date | None = None
    is_active: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("full_name") and data.get("name"):
                data["full_name"] = data["name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("date_of_birth") and data.get("dob"):
                data["date_of_birth"] = data["dob"]
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("full_name", mode="before")
    @classmethod
    def check_full_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Full name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Doctor mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


# Hospitals
class HospitalResponse(BaseModel):
    """Hospital response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str
    type: str
    area_name: str | None = None
    city_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    bed_count: int | None = None
    is_active: bool
    created_at: datetime


class HospitalCreate(BaseModel):
    """Payload to create a Hospital."""

    name: str = Field(..., max_length=150)
    type: str = Field(default="General", max_length=50)
    contact_person: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=25)
    email: EmailStr | None = None
    address: str | None = Field(default=None, max_length=255)
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = Field(default=None, max_length=10)
    latitude: float | None = None
    longitude: float | None = None
    bed_count: int | None = None

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("name", mode="before")
    @classmethod
    def check_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Hospital name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_landline_or_phone(v, field_label="Hospital contact number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


class HospitalUpdate(BaseModel):
    """Payload to update a Hospital."""

    name: str | None = None
    type: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    bed_count: int | None = None
    is_active: bool | None = None

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("name", mode="before")
    @classmethod
    def check_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Hospital name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_landline_or_phone(v, field_label="Hospital contact number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


class HospitalDoctorMapRequest(BaseModel):
    """Map a Doctor to a Hospital."""

    hospital_id: int
    doctor_id: int
    department: str | None = Field(default=None, max_length=100)
    visiting_hours: str | None = Field(default=None, max_length=100)
    is_primary: bool = False


# Chemists
class ChemistResponse(BaseModel):
    """Chemist response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    shop_name: str
    name: str | None = None
    area_name: str | None = None
    city_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    dl_number: str | None = None
    gstin: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    is_active: bool
    created_at: datetime


class ChemistCreate(BaseModel):
    """Payload to create a Chemist."""

    model_config = ConfigDict(extra="ignore")

    shop_name: str = Field(..., max_length=150)
    contact_person: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=25)
    email: EmailStr | None = None
    dl_number: str | None = Field(default=None, max_length=100)
    gstin: str | None = Field(default=None, max_length=50)
    address: str | None = Field(default=None, max_length=255)
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = Field(default=None, max_length=10)
    latitude: float | None = None
    longitude: float | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("shop_name") and data.get("name"):
                data["shop_name"] = data["name"]
            if not data.get("contact_person") and data.get("owner_name"):
                data["contact_person"] = data["owner_name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("dl_number") and (data.get("dl_no_1") or data.get("dl_no_2")):
                data["dl_number"] = data.get("dl_no_1") or data.get("dl_no_2")
            if not data.get("gstin") and data.get("gst_no"):
                data["gstin"] = data.get("gst_no")
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("shop_name", mode="before")
    @classmethod
    def check_shop_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Chemist shop name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Chemist mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


class ChemistUpdate(BaseModel):
    """Payload to update a Chemist."""

    model_config = ConfigDict(extra="ignore")

    shop_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    dl_number: str | None = None
    gstin: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    is_active: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("shop_name") and data.get("name"):
                data["shop_name"] = data["name"]
            if not data.get("contact_person") and data.get("owner_name"):
                data["contact_person"] = data["owner_name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("dl_number") and (data.get("dl_no_1") or data.get("dl_no_2")):
                data["dl_number"] = data.get("dl_no_1") or data.get("dl_no_2")
            if not data.get("gstin") and data.get("gst_no"):
                data["gstin"] = data.get("gst_no")
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("shop_name", mode="before")
    @classmethod
    def check_shop_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Chemist shop name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Chemist mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


# Stockists
class StockistResponse(BaseModel):
    """Stockist response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    agency_name: str
    name: str | None = None
    area_name: str | None = None
    city_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: str | None = None
    dl_number: str | None = None
    gstin: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    credit_days: int
    is_active: bool
    created_at: datetime


class StockistCreate(BaseModel):
    """Payload to create a Stockist."""

    model_config = ConfigDict(extra="ignore")

    agency_name: str = Field(..., max_length=150)
    contact_person: str | None = Field(default=None, max_length=100)
    phone: str | None = Field(default=None, max_length=25)
    email: EmailStr | None = None
    dl_number: str | None = Field(default=None, max_length=100)
    gstin: str | None = Field(default=None, max_length=50)
    address: str | None = Field(default=None, max_length=255)
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = Field(default=None, max_length=10)
    latitude: float | None = None
    longitude: float | None = None
    credit_days: int = 30

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("agency_name") and data.get("name"):
                data["agency_name"] = data["name"]
            if not data.get("contact_person") and data.get("owner_name"):
                data["contact_person"] = data["owner_name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("dl_number") and (data.get("dl_no_1") or data.get("dl_no_2")):
                data["dl_number"] = data.get("dl_no_1") or data.get("dl_no_2")
            if not data.get("gstin") and data.get("gst_no"):
                data["gstin"] = data.get("gst_no")
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("agency_name", mode="before")
    @classmethod
    def check_agency_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Stockist agency name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Stockist mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


class StockistUpdate(BaseModel):
    """Payload to update a Stockist."""

    model_config = ConfigDict(extra="ignore")

    agency_name: str | None = None
    contact_person: str | None = None
    phone: str | None = None
    email: EmailStr | None = None
    dl_number: str | None = None
    gstin: str | None = None
    address: str | None = None
    area_id: int | None = None
    territory_id: int | None = None
    pincode: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    credit_days: int | None = None
    is_active: bool | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if not data.get("agency_name") and data.get("name"):
                data["agency_name"] = data["name"]
            if not data.get("contact_person") and data.get("owner_name"):
                data["contact_person"] = data["owner_name"]
            if not data.get("phone") and (data.get("mobile_no") or data.get("phone_no")):
                data["phone"] = data.get("mobile_no") or data.get("phone_no")
            if not data.get("dl_number") and (data.get("dl_no_1") or data.get("dl_no_2")):
                data["dl_number"] = data.get("dl_no_1") or data.get("dl_no_2")
            if not data.get("gstin") and data.get("gst_no"):
                data["gstin"] = data.get("gst_no")
            if not data.get("address"):
                lines = [data.get("address_line1"), data.get("address_line2"), data.get("address_line3")]
                combined = ", ".join(str(line).strip() for line in lines if line)
                if combined:
                    data["address"] = combined
        return data

    @field_validator("email", mode="before")
    @classmethod
    def empty_email_to_none(cls, v: Any) -> Any:
        if v == "" or v is None:
            return None
        return v

    @field_validator("agency_name", mode="before")
    @classmethod
    def check_agency_name(cls, v: Any) -> str | None:
        if v is None:
            return None
        return require_non_blank(str(v), "Stockist agency name")

    @field_validator("phone", mode="before")
    @classmethod
    def check_phone(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Stockist mobile number")

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)


# Nearby Customers
class NearbyCustomerItem(BaseModel):
    """Customer found nearby using Haversine calculation."""

    id: int
    customer_type: str = Field(..., description="DOCTOR, CHEMIST, STOCKIST, HOSPITAL")
    name: str
    category_or_type: str | None = None
    address: str | None = None
    phone: str | None = None
    latitude: float
    longitude: float
    distance_meters: float
    in_geofence: bool


class ImportRowError(BaseModel):
    """Error encountered during customer batch import."""

    row_number: int
    entity: str
    error_message: str


class ImportReportResponse(BaseModel):
    """Summary report of Excel/CSV batch import."""

    total_rows: int
    imported_count: int
    failed_count: int
    errors: list[ImportRowError] = []
