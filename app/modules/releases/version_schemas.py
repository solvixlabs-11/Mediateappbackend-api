"""Pydantic schemas for app version management."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Platform = Literal["ANDROID", "WEB"]
ReleaseStatus = Literal["DRAFT", "PUBLISHED", "DEACTIVATED", "RETIRED"]
UpdateType = Literal["OPTIONAL", "MANDATORY"]
AdoptionState = Literal["UP_TO_DATE", "OUTDATED", "UNSUPPORTED", "NOT_REPORTED"]

MAX_VERSION_CODE = 2_100_000_000  # the highest versionCode Google Play accepts

VersionCode = Annotated[int, Field(ge=1, le=MAX_VERSION_CODE)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


class ReleaseDraft(BaseModel):
    """The editable content of a draft. An edit replaces all of it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version_name: str = Field(..., pattern=r"^\d{1,5}\.\d{1,5}\.\d{1,5}$", description="User-visible version, e.g. 1.2.0")
    version_code: VersionCode | None = Field(None, description="Android versionCode (required for ANDROID only)")
    build_id: str | None = Field(
        None, pattern=r"^[A-Za-z0-9._-]{1,64}$", description="Admin Web build id (WEB only; required to publish)"
    )
    update_type: UpdateType = "OPTIONAL"
    title: str = Field(..., min_length=3, max_length=200)
    summary: str = Field(..., min_length=5, max_length=500)
    release_notes: list[Note] = Field(default_factory=list, max_length=30)

    @field_validator("title", "summary")
    @classmethod
    def storable(cls, v: str) -> str:
        """These two columns are varchar: SQL Server would silently turn Hindi text into question marks."""
        try:
            v.encode("cp1252")
        except UnicodeEncodeError:
            raise ValueError("Only English characters are supported here; use the release notes for other text") from None
        return v


class ReleaseCreate(ReleaseDraft):
    platform: Platform


class PublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_live: Literal[True] = Field(
        ...,
        description="The Admin confirms that this version is already live: fully rolled out on Google Play, or "
        "deployed for the Admin Web. The server cannot check this itself.",
    )


class ReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason


class PolicyUpdate(BaseModel):
    """Only the fields sent are changed; ``minimum_version_code: null`` removes the minimum."""

    model_config = ConfigDict(extra="forbid")

    minimum_version_code: VersionCode | None = None
    notify_enabled: bool | None = None
    reason: Reason


class ReleaseOut(BaseModel):
    """A release. Fields after ``published_at`` are filled for Admins only."""

    id: int
    platform: Platform
    version_name: str
    version_code: int | None = None
    build_id: str | None = None
    status: ReleaseStatus
    update_type: UpdateType
    title: str
    summary: str
    release_notes: list[str] = Field(default_factory=list)
    is_latest: bool
    published_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    created_by: int | None = None
    created_by_name: str | None = None
    published_by: int | None = None
    published_by_name: str | None = None


class ReleasePage(BaseModel):
    items: list[ReleaseOut]
    total: int
    page: int
    page_size: int


class PolicyOut(BaseModel):
    platform: Platform
    latest_release: ReleaseOut | None = None
    minimum_version_code: int | None = None
    notify_enabled: bool
    store_url: str | None = None
    updated_at: datetime | None = None


class VersionCheckOut(BaseModel):
    platform: Platform
    update_status: Literal["UP_TO_DATE", "OPTIONAL", "MANDATORY", "NOT_EVALUATED"] = Field(
        ..., description="WEB is NOT_EVALUATED: the browser compares its own build with the deployed one"
    )
    is_supported: bool = Field(
        ...,
        description="False only when the installed versionCode is below the Admin's minimum. It says nothing about "
        "Google Play being reachable: that is known to the phone alone, and must not lock the user out.",
    )
    installed_version_code: int | None = None
    minimum_version_code: int | None = None
    latest: ReleaseOut | None = None
    store_url: str | None = None
    notify_enabled: bool
    check_interval_hours: int = Field(..., description="Suggested pause between two checks")
    policy_valid_hours: int = Field(..., description="How long a stored answer may still be applied without network")


class VersionCount(BaseModel):
    version_name: str | None = None
    version_code: int | None = None
    users: int


class AdoptionSummary(BaseModel):
    total_users: int = Field(..., description="Active users who have signed in on an Android phone")
    up_to_date: int
    outdated: int
    unsupported: int
    not_reported: int = Field(..., description="Signed in, but the app never reported a versionCode (older app)")
    users_without_device: int = Field(..., description="Active users who never signed in on an Android phone")


class AdoptionRow(BaseModel):
    user_id: int
    user_name: str
    reg_code: str | None = None
    role: str
    version_name: str | None = None
    version_code: int | None = None
    last_reported_at: datetime | None = None
    state: AdoptionState


class AdoptionOut(BaseModel):
    latest_version_code: int | None = None
    minimum_version_code: int | None = None
    summary: AdoptionSummary
    versions: list[VersionCount]
    items: list[AdoptionRow]
    total: int
    page: int
    page_size: int
