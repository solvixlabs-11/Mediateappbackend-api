"""Pydantic schemas for Authentication and Session requests/responses."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.common.validators import require_non_blank

# Browser device ids start with this, so a stored session tells by itself whether it is a browser or a phone.
WEB_DEVICE_PREFIX = "web-"


class DeviceInfo(BaseModel):
    """Client-reported device identity and posture (a risk signal only; never trusted on its own)."""

    device_id: str = Field(..., min_length=8, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
    platform: str | None = Field(default=None, max_length=20)
    model: str | None = Field(default=None, max_length=100)
    os_version: str | None = Field(default=None, max_length=40)
    app_version: str | None = Field(default=None, max_length=40)

    @property
    def is_web(self) -> bool:
        return self.device_id.startswith(WEB_DEVICE_PREFIX)

    @model_validator(mode="after")
    def _platform_matches_id(self) -> "DeviceInfo":
        if ((self.platform or "").lower() == "web") != self.is_web:
            raise ValueError("The device ID does not match the platform")
        return self


class LoginRequest(BaseModel):
    """Sign-in for every role (Admin, Manager, MR): Registration Code + registered mobile number.

    Format checks only; whether the pair belongs to an active MR is decided by the server.
    """

    reg_code: str = Field(..., min_length=3, max_length=20, description="Registration Code, e.g. MED01")
    mobile: str = Field(..., min_length=10, max_length=16, description="Registered 10-digit mobile number")
    # Required for sign-in. Optional here so the server can answer an old client with a clear message, not a 422.
    device: DeviceInfo | None = None

    @field_validator("reg_code", mode="before")
    @classmethod
    def strip_reg_code(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Registration code")

    @field_validator("mobile", mode="before")
    @classmethod
    def strip_mobile(cls, v: Any) -> str:
        return require_non_blank(str(v) if v is not None else None, "Mobile number")


class SessionInfo(BaseModel):
    """An active login session (one refresh-token family)."""

    session_id: str
    device_id: str | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    current: bool = False


class UserSummary(BaseModel):
    """Safe user profile overview without sensitive credentials."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    full_name: str
    phone: str | None = None
    reg_code: str | None = None
    role: str
    force_password_change: bool = False
    permissions: list[str] = []


class TokenResponse(BaseModel):
    """JWT access token and rotating refresh token response."""

    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int = Field(..., description="Access token expiration in seconds")
    user: UserSummary


class RefreshTokenRequest(BaseModel):
    """Refresh token payload used to rotate tokens."""

    refresh_token: str = Field(..., description="The opaque refresh token string")
    device: DeviceInfo | None = Field(
        default=None,
        description="Only used to give a session from before device ids its identity; ignored for all others",
    )


class LogoutRequest(BaseModel):
    """Optional payload to explicitly specify the refresh token to revoke."""

    refresh_token: str | None = None


class MessageResponse(BaseModel):
    """Generic status response."""

    message: str
    success: bool = True


class AuthConfigResponse(BaseModel):
    """Dynamic auth configuration and available roles provided by backend."""

    project_name: str
    version: str
    environment: str
    roles: list[str]
    company_name: str | None = None
    company_code: str | None = None
    logo_url: str | None = None
