"""Timezone, date range, and formatting helpers for Reports."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException

IST = ZoneInfo("Asia/Kolkata")


def parse_date_string(date_str: str) -> date:
    """Parse date string flexibly supporting YYYY-MM-DD, YYYY-M-D, DD-MM-YYYY, etc."""
    s = date_str.strip()
    if "-" in s:
        parts = s.split("-")
        if len(parts) == 3:
            if len(parts[0]) == 4:
                return date(int(parts[0]), int(parts[1]), int(parts[2]))
            elif len(parts[2]) == 4:
                return date(int(parts[2]), int(parts[1]), int(parts[0]))
    elif "/" in s:
        parts = s.split("/")
        if len(parts) == 3:
            if len(parts[0]) == 4:
                return date(int(parts[0]), int(parts[1]), int(parts[2]))
            elif len(parts[2]) == 4:
                return date(int(parts[2]), int(parts[1]), int(parts[0]))
    return date.fromisoformat(s)


def resolve_date_range(
    from_date_str: str | None,
    to_date_str: str | None,
    max_days: int = 92,
) -> tuple[datetime, datetime, date, date]:
    """Parse date strings, validate range <= 92 days, and return UTC bounding datetimes."""
    now_ist = datetime.now(IST)

    try:
        to_date = parse_date_string(to_date_str) if to_date_str else now_ist.date()
    except Exception as err:
        raise HTTPException(
            status_code=400,
            detail="Invalid to_date format, expected YYYY-MM-DD",
            headers={"X-Error-Code": "INVALID_FILTER"},
        ) from err

    try:
        from_date = (
            parse_date_string(from_date_str) if from_date_str else (to_date - timedelta(days=30))
        )
    except Exception as err:
        raise HTTPException(
            status_code=400,
            detail="Invalid from_date format, expected YYYY-MM-DD",
            headers={"X-Error-Code": "INVALID_FILTER"},
        ) from err

    if from_date > to_date:
        raise HTTPException(
            status_code=400,
            detail="Start date cannot be after end date",
            headers={"X-Error-Code": "INVALID_FILTER"},
        )

    if (to_date - from_date).days > max_days:
        raise HTTPException(
            status_code=400,
            detail=f"Date range exceeds maximum allowed {max_days} days",
            headers={"X-Error-Code": "REPORT_RANGE_TOO_LARGE"},
        )

    # 00:00:00.000000 IST converted to UTC
    start_dt_ist = datetime(from_date.year, from_date.month, from_date.day, 0, 0, 0, tzinfo=IST)
    start_utc = start_dt_ist.astimezone(UTC).replace(tzinfo=None)

    # 23:59:59.999999 IST converted to UTC
    end_dt_ist = datetime(to_date.year, to_date.month, to_date.day, 23, 59, 59, 999999, tzinfo=IST)
    end_utc = end_dt_ist.astimezone(UTC).replace(tzinfo=None)

    return start_utc, end_utc, from_date, to_date


def utc_to_ist_str(dt: datetime | None, fmt: str = "%Y-%m-%d %I:%M %p") -> str:
    """Format UTC datetime into Asia/Kolkata localized string."""
    if not dt:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    ist_dt = dt.astimezone(IST)
    return ist_dt.strftime(fmt)


def utc_to_ist_date(dt: datetime | None) -> str:
    """Format UTC datetime into YYYY-MM-DD in Asia/Kolkata."""
    return utc_to_ist_str(dt, fmt="%Y-%m-%d")


def utc_to_ist_time(dt: datetime | None) -> str:
    """Format UTC datetime into 12-hour hh:mm AM/PM in Asia/Kolkata."""
    return utc_to_ist_str(dt, fmt="%I:%M %p")


def visit_conditions(user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[Any]:
    """Conditions every visit-based report applies: not deleted, by people in scope, inside the period."""
    from app.modules.dcr.models import DcrVisit

    conds: list[Any] = [DcrVisit.deleted_at.is_(None)]
    if user_ids is not None:
        conds.append(DcrVisit.user_id.in_(user_ids or [0]))
    if start_utc and end_utc:
        # A visit belongs to its DCR (working) date; the period is a range of IST days
        first = start_utc.replace(tzinfo=UTC).astimezone(IST).date()
        last = end_utc.replace(tzinfo=UTC).astimezone(IST).date()
        conds += [DcrVisit.dcr_date >= first, DcrVisit.dcr_date <= last]
    return conds


def id_values(value: Any) -> list[int]:
    items = value if isinstance(value, list) else ([] if value in (None, "") else str(value).split(","))
    return [int(v) for v in items if str(v).strip().lstrip("-").isdigit()]


def customer_conditions(model: Any, filters: dict[str, Any]) -> list[Any]:
    """Doctor/Chemist/Stockist filters from the report form: status, territories, states, cities, specialities."""
    from sqlalchemy import select

    from app.modules.masters.models import Area, City

    conds: list[Any] = []
    status = str(filters.get("status") or "ALL").upper()
    if status == "ACTIVE":
        conds.append(model.is_active == True)  # noqa: E712
    elif status == "INACTIVE":
        conds.append(model.is_active == False)  # noqa: E712
    territories = id_values(filters.get("territories"))
    if territories:
        conds.append(model.territory_id.in_(territories))
    cities = id_values(filters.get("cities"))
    states = id_values(filters.get("states"))
    if cities:
        conds.append(model.area_id.in_(select(Area.id).where(Area.city_id.in_(cities))))
    elif states:
        conds.append(
            model.area_id.in_(select(Area.id).join(City, City.id == Area.city_id).where(City.state_id.in_(states)))
        )
    specialities = filters.get("specialities")
    if specialities and hasattr(model, "specialization"):
        names = specialities if isinstance(specialities, list) else [specialities]
        conds.append(model.specialization.in_([str(n) for n in names]))
    return conds


FIELD_ROLES = ("MR", "MANAGER")


def field_users(db: Any, user_ids: list[int] | None, *, active_only: bool = True) -> list[Any]:
    """MRs and Managers in the caller's scope (Admin accounts are never report rows), sorted by name."""
    from sqlalchemy import select

    from app.modules.users.models import Role, User

    q = select(User).join(Role, Role.id == User.role_id).where(
        Role.code.in_(FIELD_ROLES), User.is_deleted == False  # noqa: E712
    )
    if active_only:
        q = q.where(User.is_active == True)  # noqa: E712
    if user_ids is not None:
        q = q.where(User.id.in_(user_ids or [0]))
    return list(db.execute(q.order_by(User.full_name)).scalars().all())


def designations_for(db: Any, ids: list[int], *, with_code: bool = False) -> dict[int, Any]:
    """Each employee's designation from their active territory mapping (the only place designations live)."""
    from sqlalchemy import select

    from app.modules.hierarchy.models import EmployeeTerritoryMapping
    from app.modules.masters.models import Designation

    rows = db.execute(
        select(EmployeeTerritoryMapping.employee_id, Designation.name, Designation.code)
        .join(Designation, Designation.id == EmployeeTerritoryMapping.designation_id)
        .where(EmployeeTerritoryMapping.employee_id.in_(ids or [0]), EmployeeTerritoryMapping.is_active == True)  # noqa: E712
    ).all()
    if with_code:
        return {emp: ((code or "").strip(), (name or "").strip()) for emp, name, code in rows if name}  # type: ignore[misc]
    return {emp: (name or "").strip() for emp, name, _ in rows if name}


def ist_dates(start_utc: datetime | None, end_utc: datetime | None) -> tuple[date | None, date | None]:
    """The IST calendar days a UTC period covers (None, None when the report has no period)."""
    if not (start_utc and end_utc):
        return None, None
    return (
        start_utc.replace(tzinfo=UTC).astimezone(IST).date(),
        end_utc.replace(tzinfo=UTC).astimezone(IST).date(),
    )

