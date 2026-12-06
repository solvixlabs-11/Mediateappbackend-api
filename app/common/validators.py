"""Reusable Pydantic & service-layer validators matching Web and Mobile frontend rules."""

from __future__ import annotations

import re
from datetime import date

INDIAN_MOBILE_REGEX = re.compile(r"^[6-9]\d{9}$")
E164_INDIAN_MOBILE_REGEX = re.compile(r"^\+91[6-9]\d{9}$")
PINCODE_REGEX = re.compile(r"^\d{6}$")
PAN_REGEX = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
LANDLINE_ALLOWED_CHARS_REGEX = re.compile(r"^[0-9+\-\s()]+$")
HTTP_URL_REGEX = re.compile(r"^https?://\S+$", re.IGNORECASE)


def clean_optional_str(value: str | None) -> str | None:
    """Strip surrounding whitespace and collapse blank strings to None."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def require_non_blank(value: str | None, field_label: str = "Value") -> str:
    """Ensure required string fields do not consist solely of whitespace."""
    if value is None:
        raise ValueError(f"{field_label} is required.")
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_label} cannot be blank or spaces only.")
    return stripped


def normalize_mobile_number(
    value: str | None,
    *,
    strip_country_code: bool = False,
) -> str | None:
    """Normalize a mobile number string while preserving invalid formats for strict checks."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None

    if strip_country_code:
        compact = re.sub(r"[\s\-()]", "", cleaned)
        match = re.match(r"^(?:\+91|91|0)([6-9]\d{9})$", compact)
        if match:
            return match.group(1)

    return cleaned


REG_CODE_PREFIX = "MED"
_REG_CODE_INPUT_REGEX = re.compile(r"^MED\s*-?\s*0*(\d{1,6})$")


def normalize_reg_code(value: str | None) -> str | None:
    """Canonical MR Registration Code: upper-case ``MED`` + number padded to at least two digits.

    ``med1``, ``MED01``, ``Med-001`` all become ``MED01``; ``med118`` becomes ``MED118``. Returns None for
    blank input and raises ValueError for anything that is not a MED code.
    """
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    match = _REG_CODE_INPUT_REGEX.match(cleaned.upper())
    if not match or int(match.group(1)) == 0:
        raise ValueError("Registration code must look like MED01 (MED followed by a number).")
    return f"{REG_CODE_PREFIX}{int(match.group(1)):02d}"


def reg_code_number(code: str) -> int:
    """Numeric part of a canonical registration code (MED118 -> 118)."""
    return int(code[len(REG_CODE_PREFIX):])


def mobile_match_key(value: str | None) -> str | None:
    """The bare 10-digit Indian mobile used to compare numbers stored as 98..., +9198... or 098...; else None."""
    cleaned = normalize_mobile_number(value, strip_country_code=True)
    return cleaned if cleaned and INDIAN_MOBILE_REGEX.match(cleaned) else None


def validate_indian_mobile(
    value: str | None,
    *,
    required: bool = False,
    preserve_e164: bool = True,
    field_label: str = "Mobile number",
) -> str | None:
    """
    Validate an Indian mobile number.

    Rules:
    - Strictly 10 numeric digits starting with 6, 7, 8, or 9.
    - When `preserve_e164=True`, existing `+91[6-9]\\d{9}` records remain valid and preserved for API compatibility.
    - Rejects non-numeric characters, <10 digits, >10 digits, or invalid leading digits (0-5).
    """
    cleaned = normalize_mobile_number(value, strip_country_code=False)
    if cleaned is None:
        if required:
            raise ValueError(f"{field_label} is required.")
        return None

    if preserve_e164 and E164_INDIAN_MOBILE_REGEX.match(cleaned):
        return cleaned

    if re.search(r"[^0-9+]", cleaned) or ("+" in cleaned and not cleaned.startswith("+")):
        raise ValueError(f"{field_label} must contain numeric digits only.")

    digits_only = cleaned[3:] if preserve_e164 and cleaned.startswith("+91") else cleaned
    if not digits_only.isdigit():
        raise ValueError(f"{field_label} must contain numeric digits only.")

    if len(digits_only) != 10:
        raise ValueError(f"{field_label} must be exactly 10 digits.")

    if not INDIAN_MOBILE_REGEX.match(digits_only):
        raise ValueError(f"{field_label} must start with 6, 7, 8, or 9.")

    return cleaned


def validate_landline_or_phone(
    value: str | None,
    *,
    field_label: str = "Phone number",
) -> str | None:
    """Validate optional landline / institutional contact numbers without blocking STD codes."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None

    if not LANDLINE_ALLOWED_CHARS_REGEX.match(cleaned):
        raise ValueError(f"{field_label} contains invalid characters.")

    digits = re.sub(r"\D", "", cleaned)
    if len(digits) < 6 or len(digits) > 15:
        raise ValueError(f"{field_label} must contain between 6 and 15 digits.")

    return cleaned


def validate_pincode(value: str | None) -> str | None:
    """Validate optional 6-digit Indian postal pincode."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    if not PINCODE_REGEX.match(cleaned):
        raise ValueError("Pin code must be a valid 6-digit number.")
    return cleaned


def validate_optional_email(value: str | None) -> str | None:
    """Normalize and validate an optional email string."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    if not EMAIL_REGEX.match(cleaned):
        raise ValueError("Please enter a valid email address.")
    return cleaned


def validate_pan(value: str | None) -> str | None:
    """Normalize and validate optional Indian PAN identifier (ABCDE1234F)."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    upper = cleaned.upper()
    if not PAN_REGEX.match(upper):
        raise ValueError("PAN number must match format ABCDE1234F.")
    return upper


def validate_optional_url(value: str | None, *, field_label: str = "URL") -> str | None:
    """Normalize and validate optional HTTP/HTTPS URLs."""
    cleaned = clean_optional_str(value)
    if cleaned is None:
        return None
    if not HTTP_URL_REGEX.match(cleaned):
        raise ValueError(f"{field_label} must start with http:// or https://.")
    return cleaned


def validate_non_negative(value: float | int | None, field_label: str = "Value") -> float | int | None:
    """Ensure optional numeric values are not negative."""
    if value is not None and value < 0:
        raise ValueError(f"{field_label} cannot be negative.")
    return value


def validate_date_order(
    start_date: date | None,
    end_date: date | None,
    *,
    strict: bool = False,
    start_label: str = "start_date",
    end_label: str = "end_date",
) -> None:
    """Verify start_date <= end_date (or strictly < when strict=True)."""
    if start_date is None or end_date is None:
        return
    if strict and start_date >= end_date:
        raise ValueError(f"{start_label} must be strictly before {end_label}.")
    if not strict and start_date > end_date:
        raise ValueError(f"{end_label} cannot be earlier than {start_label}.")
