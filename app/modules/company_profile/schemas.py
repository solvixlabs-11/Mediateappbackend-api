"""Pydantic schemas for Company Profile."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.common.validators import (
    clean_optional_str,
    require_non_blank,
    validate_indian_mobile,
    validate_landline_or_phone,
    validate_optional_email,
    validate_optional_url,
    validate_pincode,
)


class CompanyProfileResponse(BaseModel):
    """Company profile overview response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    company_name: str
    company_code: str
    area: str | None = None
    address: str | None = None
    city: str | None = None
    state: str | None = None
    pincode: str | None = None
    phone_no: str | None = None
    mobile_no: str | None = None
    email: str | None = None
    website: str | None = None
    logo_file_id: int | None = None
    signature_file_id: int | None = None
    logo_url: str | None = None
    signature_url: str | None = None
    is_active: bool
    updated_at: datetime


class CompanyProfileUpdateRequest(BaseModel):
    """Payload to update company profile."""

    company_name: str = Field(..., max_length=150)
    company_code: str = Field(..., max_length=50)
    area: str | None = Field(default=None, max_length=100)
    address: str | None = None
    city: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=20)
    phone_no: str | None = Field(default=None, max_length=50)
    mobile_no: str | None = Field(default=None, max_length=50)
    email: str | None = Field(default=None, max_length=100)
    website: str | None = Field(default=None, max_length=100)
    logo_file_id: int | None = None
    signature_file_id: int | None = None

    @field_validator("company_name", mode="before")
    @classmethod
    def check_company_name(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Company name")

    @field_validator("company_code", mode="before")
    @classmethod
    def check_company_code(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Company code")

    @field_validator("area", "address", "city", "state", mode="before")
    @classmethod
    def trim_text_fields(cls, v: Any) -> str | None:
        return clean_optional_str(v)

    @field_validator("pincode", mode="before")
    @classmethod
    def check_pincode(cls, v: Any) -> str | None:
        return validate_pincode(v)

    @field_validator("phone_no", mode="before")
    @classmethod
    def check_phone_no(cls, v: Any) -> str | None:
        return validate_landline_or_phone(v, field_label="Office phone")

    @field_validator("mobile_no", mode="before")
    @classmethod
    def check_mobile_no(cls, v: Any) -> str | None:
        return validate_indian_mobile(v, field_label="Official mobile")

    @field_validator("email", mode="before")
    @classmethod
    def check_email(cls, v: Any) -> str | None:
        return validate_optional_email(v)

    @field_validator("website", mode="before")
    @classmethod
    def check_website(cls, v: Any) -> str | None:
        return validate_optional_url(v, field_label="Website URL")
