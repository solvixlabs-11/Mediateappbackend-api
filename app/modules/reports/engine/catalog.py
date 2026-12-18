"""What the catalog shows for each report, and the reporting period a request asks for.

* ``served_schema``: a report only offers the filters its code really applies. Fields stored in the catalog
  table that the report would ignore are not shown, so a filter on screen always changes the result.
  Financial years were removed from the product; a stored ``financial_year`` field is served as ``year``.
* ``code_definitions``: reports declared in code (``catalog`` attribute) that have no catalog row yet are
  listed too, so new reports need no database write.
* ``period_from_filters``: date range, month + year, or a whole year, as UTC bounds of IST days.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException

from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.utils import IST, parse_date_string, resolve_date_range

# Every report applies these: the period (through start/end) and the people (through the scope check).
COMMON_FILTERS = frozenset({"month", "year", "date_range", "from_date", "to_date", "employees", "employee"})


def served_schema(key: str, schema: dict[str, Any] | None) -> dict[str, Any]:
    cls = ReportEngineRegistry._registry.get(key)
    if cls is not None and getattr(cls, "filter_fields", None):
        # filters declared in code win over the stored catalog row (no database write needed to change them)
        return {**(schema or {}), "fields": [dict(f) for f in cls.filter_fields]}
    allowed = COMMON_FILTERS | frozenset(getattr(cls, "extra_filters", ())) if cls else None
    fields: list[dict[str, Any]] = []
    for field in (schema or {}).get("fields", []):
        name = field.get("name")
        if name == "financial_year":
            field = {"name": "year", "label": "Year", "type": "year", "required": bool(field.get("required"))}
            name = "year"
        if allowed is not None and name not in allowed:
            continue
        if any(f.get("name") == name for f in fields):
            continue
        fields.append(field)
    return {**(schema or {}), "fields": fields}


def code_definitions(existing_keys: Iterable[str]) -> list[SimpleNamespace]:
    existing = set(existing_keys)
    out = []
    for cls in ReportEngineRegistry.get_all():
        cat = getattr(cls, "catalog", None)
        if not cat or cls.key in existing:
            continue
        out.append(
            SimpleNamespace(
                key=cls.key,
                name=cls.title,
                group=cls.group,
                description=cls.description,
                sort_order=cat.get("sort_order", 900),
                status="AVAILABLE",
                unavailable_reason=None,
                formats=["screen", "xlsx", "pdf"],
                filter_schema=cat.get("filter_schema", {"fields": []}),
                allowed_roles=list(cls.allowed_roles),
                data_as_of_source=None,
                is_active=True,
            )
        )
    return out


def _ist_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    start = datetime(first.year, first.month, first.day, tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
    end = datetime(last.year, last.month, last.day, 23, 59, 59, 999999, tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
    return start, end


def _int(value: Any, label: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400, detail=f"Invalid {label}", headers={"X-Error-Code": "INVALID_FILTER"}
        ) from None


def _month(value: Any) -> int:
    """1-12 from a number, a numeric string or a month name (raises 400 otherwise)."""
    from app.modules.reports.definitions.tour_plan_status import parse_month

    return parse_month(value)


def period_from_filters(
    filters: dict[str, Any], max_days: int = 92
) -> tuple[datetime | None, datetime | None, date | None, date | None]:
    """UTC start/end plus the IST dates, or all None when the request has no period."""
    rng = filters.get("date_range")
    if isinstance(rng, dict) and (rng.get("from") or rng.get("to")):
        return resolve_date_range(rng.get("from"), rng.get("to"), max_days=max_days)
    if filters.get("from_date") or filters.get("to_date"):
        return resolve_date_range(filters.get("from_date"), filters.get("to_date"), max_days=max_days)
    month, year = filters.get("month"), filters.get("year")
    if month not in (None, ""):
        m = _month(month)
        y = _int(year, "year") if year not in (None, "") else datetime.now(IST).year
        first, last = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
        return (*_ist_bounds(first, last), first, last)
    if year not in (None, ""):
        y = _int(year, "year")
        first, last = date(y, 1, 1), date(y, 12, 31)
        return (*_ist_bounds(first, last), first, last)
    if filters.get("date"):
        d = parse_date_string(str(filters["date"]))
        return (*_ist_bounds(d, d), d, d)
    return None, None, None, None


def legacy_financial_year(filters: dict[str, Any] | None) -> dict[str, Any]:
    """Older clients send ``financial_year`` (removed feature); turn it into the calendar ``year`` it means."""
    out = dict(filters or {})
    fy = out.get("financial_year")
    if fy in (None, "") or out.get("year") not in (None, ""):
        return out
    digits = re.sub(r"\D", "", str(fy))
    if len(digits) == 4 and digits[:2] != "20":  # "2627" -> April 2026 .. March 2027
        start = 2000 + int(digits[:2])
    elif len(digits) >= 4:  # "2026-27"
        start = int(digits[:4])
    else:
        return out
    month = out.get("month")
    try:
        m = _month(month) if month not in (None, "") else 4
    except HTTPException:
        m = 4
    out["year"] = start if m >= 4 else start + 1
    return out


# ------------------------------------------------------------------ who may open which report
# The server's policy, enforced on the catalog, the definition, every run and every export. It is kept in code
# (not in the seeded catalog rows) so a stale or edited catalog row can never widen access. Admin: everything.
MR_REPORTS = frozenset({
    "daily_call_report", "visit_list", "mr_daily_punching", "mr_attendance", "pending_dcr", "deviation_report",
    "tour_plan_report", "leave_report", "meeting_report", "not_seen_doctor", "doctor_list", "chemist_list",
    "doctor_monthly_summary", "route_master", "doctor_chemist_call", "doctor_type_wise",
})
# A Manager's own reports plus the team analyses (always limited to self + current team by the scope check).
MANAGER_REPORTS = MR_REPORTS | frozenset({
    "mr_wise_visit_detail", "mr_visits_analysis", "doctor_chemist_call", "visit_analysis", "area_wise_visits",
    "doctor_yearly_summary", "docsp_stats", "doctor_category_wise", "doctor_type_wise", "route_master",
    "planned_vs_actual", "field_force_health", "tour_plan_status", "unassigned_mr_customer", "not_login_web",
    "designation_visits_analysis", "territory_hierarchy_report", "management_summary",
    "unassigned_customers_division",
})
ROLE_REPORTS: dict[str, frozenset[str]] = {"MR": MR_REPORTS, "MANAGER": MANAGER_REPORTS}


def role_may_open(role: str, key: str) -> bool:
    if role == "ADMIN":
        return True
    return key in ROLE_REPORTS.get(role, frozenset())


def roles_for(key: str) -> list[str]:
    return ["ADMIN", *[r for r in ("MANAGER", "MR") if key in ROLE_REPORTS[r]]]


# Readable names (the seeded catalog uses legacy ERP file names such as "MR_Wise_Attendence_Report").
DISPLAY_NAMES = {
    "daily_call_report": "Daily Call Report",
    "visit_list": "Visit List",
    "mr_daily_punching": "MR Daily Punching Report",
    "mr_attendance": "MR Wise Attendance Report",
    "pending_dcr": "Pending DCR",
    "deviation_report": "Plan Deviation Report",
    "tour_plan_report": "Tour Plan Report",
    "leave_report": "Leave Report",
    "meeting_report": "Meeting Report",
    "not_seen_doctor": "Doctors Not Visited",
    "doctor_list": "Doctor List",
    "chemist_list": "Chemist List",
    "doctor_monthly_summary": "MR Doctor Wise Monthly Summary",
    "mr_wise_visit_detail": "MR-wise Visit Detail",
    "mr_visits_analysis": "MR-wise Visits Analysis",
    "doctor_chemist_call": "MR Wise Doctor Chemist Call Report",
    "visit_analysis": "Productivity Analysis",
    "area_wise_visits": "Area-wise Visits",
    "doctor_yearly_summary": "Doctor Visits - Quarterly",
    "docsp_stats": "Speciality-wise Doctor Coverage",
    "doctor_category_wise": "Category-wise Doctor Coverage",
    "doctor_type_wise": "MR Wise Doctor Type Wise Visits Report",
    "route_master": "MR Wise Route Master Report",
    "planned_vs_actual": "Planned vs Actual",
    "field_force_health": "Field Force Health",
    "tour_plan_status": "Tour Plan Status",
    "unassigned_mr_customer": "MRs Without Customers",
    "not_login_web": "Not Logged In",
    "designation_visits_analysis": "Designation-wise Visits",
    "management_summary": "Management Summary",
    "territory_hierarchy_report": "Territory Hierarchy",
    "unassigned_customers_division": "Customers Without Territory",
    "unassigned_mr_division": "MRs Without Division",
    "track_report": "Track Report",
    "induction_report": "Induction Report",
}


def display_name(key: str, stored: str) -> str:
    return DISPLAY_NAMES.get(key, stored)


def description_for(key: str, stored: str | None) -> str:
    """The report's own (current) description when its code has one, else the stored text."""
    cls = ReportEngineRegistry._registry.get(key)
    return (getattr(cls, "description", None) or stored or "") if cls else (stored or "")

