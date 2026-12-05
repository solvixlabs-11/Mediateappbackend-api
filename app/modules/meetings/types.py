"""Meeting type catalogue: labels, per-type detail fields and who may create each type.

The backend is the single source of truth. Web and mobile render their forms from
``GET /meetings/types`` and the service validates ``details`` against the same definitions.
Creating a meeting is still gated first by ``core/rbac.py`` (MANAGER cannot POST /meetings);
the role sets below are the second, per-type gate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ADMIN_ROLES = ("ADMIN", "ERP ADMIN")
ALL_ROLES = (*ADMIN_ROLES, "MANAGER", "MR")
MANAGEMENT_ROLES = (*ADMIN_ROLES, "MANAGER")


@dataclass(frozen=True)
class DetailField:
    key: str
    label: str
    kind: str = "text"  # text | textarea | number
    required: bool = False
    max_length: int = 500
    min_value: int | None = None
    max_value: int | None = None
    placeholder: str | None = None


@dataclass(frozen=True)
class MeetingTypeDef:
    value: str
    label: str
    create_roles: tuple[str, ...] = ALL_ROLES
    fields: tuple[DetailField, ...] = field(default_factory=tuple)


MEETING_TYPES: tuple[MeetingTypeDef, ...] = (
    MeetingTypeDef("CYCLE_MEETING", "Cycle Meeting"),
    MeetingTypeDef("BUSINESS_REVIEW", "Business Review"),
    MeetingTypeDef("FIELD_TRAINING", "Field Training"),
    MeetingTypeDef("ANNUAL_CONFERENCE", "Annual Conference"),
    MeetingTypeDef(
        "CONFERENCE_MEETING",
        "Conference Meeting",
        create_roles=ALL_ROLES,
        fields=(
            DetailField("organising_body", "Organising body", required=True, max_length=150,
                        placeholder="Association / company hosting the conference"),
            DetailField("expected_attendees", "Expected attendees", kind="number", required=True,
                        min_value=1, max_value=100000),
            DetailField("speakers", "Speakers / key guests", kind="textarea", max_length=1000),
            DetailField("topics", "Topics / sessions", kind="textarea", max_length=1000),
        ),
    ),
    MeetingTypeDef(
        "STAFF_MEETING",
        "Staff Meeting",
        create_roles=MANAGEMENT_ROLES,
        fields=(
            DetailField("department", "Department / team", required=True, max_length=150),
            DetailField("attendees", "Attendees", kind="textarea", required=True, max_length=1000,
                        placeholder="Names or roles invited"),
            DetailField("discussion_points", "Discussion points", kind="textarea", required=True,
                        max_length=1000),
        ),
    ),
    MeetingTypeDef(
        "MANAGER_MEETING",
        "Manager Meeting",
        create_roles=MANAGEMENT_ROLES,
        fields=(
            DetailField("review_focus", "Review focus", required=True, max_length=250,
                        placeholder="e.g. Zone performance, hiring, escalations"),
            DetailField("participants", "Participating managers", kind="textarea", required=True,
                        max_length=1000),
            DetailField("action_items", "Action items", kind="textarea", max_length=1000),
        ),
    ),
)

_BY_VALUE = {t.value: t for t in MEETING_TYPES}


def get_type(value: str) -> MeetingTypeDef | None:
    return _BY_VALUE.get(value)


def validate_details(type_def: MeetingTypeDef, details: dict | None) -> dict | None:
    """Return cleaned details for the type, or raise ``ValueError`` with a user-facing message."""
    raw = details or {}
    allowed = {f.key for f in type_def.fields}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(f"{type_def.label} does not accept: {', '.join(unknown)}.")
    cleaned: dict = {}
    for f in type_def.fields:
        value = raw.get(f.key)
        if isinstance(value, str):
            value = value.strip()
        if value in (None, ""):
            if f.required:
                raise ValueError(f"{f.label} is required for a {type_def.label}.")
            continue
        if f.kind == "number":
            if isinstance(value, bool):
                raise ValueError(f"{f.label} must be a whole number.")
            try:
                num = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{f.label} must be a whole number.") from None
            if f.min_value is not None and num < f.min_value:
                raise ValueError(f"{f.label} must be at least {f.min_value}.")
            if f.max_value is not None and num > f.max_value:
                raise ValueError(f"{f.label} must be at most {f.max_value}.")
            cleaned[f.key] = num
        else:
            if not isinstance(value, str):
                raise ValueError(f"{f.label} must be text.")
            if len(value) > f.max_length:
                raise ValueError(f"{f.label} must be {f.max_length} characters or fewer.")
            cleaned[f.key] = value
    return cleaned or None
