"""Server-side Tour Plan check for field visits.

Switched by the system setting ``tour_plan.enforcement`` (default OFF) and limited to the roles listed in
``tour_plan.enforcement_roles`` (default ``MR``). When it applies, a visit must follow the caller's APPROVED plan
entry for the server's business date (IST "today"; the client's date is never used):

* no approved plan / entry for today              -> ``NO_APPROVED_PLAN``
* the day is a weekly off, holiday, leave or meeting -> ``NOT_WORKING_DAY``
* the customer has no area (or none is named)      -> ``CUSTOMER_AREA_MISSING`` (also logged for Admin review)
* the day's area is not (or no longer) assigned    -> ``AREA_NOT_AUTHORISED``
* the customer's area is none of the day's areas -> ``TOUR_AREA_MISMATCH``

An APPROVED route deviation for the day covering the customer's area lets the visit through.

Every refusal is stored in ``tp_visit_rejections`` (committed even though the visit is refused). Hospitals are not
restricted (they carry no assignment). This check runs AFTER the existing authorization, date, GPS and posture
checks and never replaces any of them. Customer master records are never modified here.
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.core.visibility import ADMIN_CODES
from app.db.mixins import utc_now
from app.modules.customers.access import resolve_customer_ref
from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.deviations.models import RouteDeviation
from app.modules.employee_areas.service import active_assigned_area_ids
from app.modules.masters.models import Area
from app.modules.settings.service import SettingsService
from app.modules.tourplan.models import (
    TpAreaRequest,
    TpEntryArea,
    TpMonthlyPlan,
    TpPlanEntry,
    TpVisitRejection,
)
from app.modules.users.models import User

ENFORCEMENT_KEY = "tour_plan.enforcement"
ENFORCEMENT_ROLES_KEY = "tour_plan.enforcement_roles"
# reasons an approved deviation for the day can cover (it says where the employee works instead)
DEVIATION_COVERS = ("NO_APPROVED_PLAN", "TOUR_AREA_MISMATCH", "AREA_NOT_AUTHORISED")
_CUSTOMER_MODELS = {"DOCTOR": (Doctor, "doctor_id"), "CHEMIST": (Chemist, "chemist_id"), "STOCKIST": (Stockist, "stockist_id")}


def _setting(db: Session, key: str, default: str) -> str:
    return SettingsService(db).get_setting_value(key, default)


def enforcement_enabled(db: Session) -> bool:
    return _setting(db, ENFORCEMENT_KEY, "OFF").strip().upper() in ("ON", "TRUE", "1", "YES")


def enforced_roles(db: Session) -> set[str]:
    raw = _setting(db, ENFORCEMENT_ROLES_KEY, "MR")
    return {part.strip().upper() for part in raw.replace(";", ",").split(",") if part.strip()}


def _area_name(db: Session, area_id: int | None) -> str:
    area = db.get(Area, area_id) if area_id else None
    return area.name.strip() if area else "an unknown area"


class TourPlanEnforcement:
    def __init__(self, db: Session) -> None:
        self.db = db

    def applies_to(self, user: User) -> bool:
        role = user.role.code if user.role else ""
        if role in ADMIN_CODES or not enforcement_enabled(self.db):
            return False
        return role in enforced_roles(self.db)

    def _evaluate(self, user: User, day, ref) -> tuple[TpPlanEntry | None, str | None, list[int], int | None]:
        """(approved entry, reason or None when the visit follows the plan, authorised areas, customer area)."""
        customer_area = self._customer_area(ref)
        entry = self._todays_entry(user.id, day)
        if entry is None:
            return None, "NO_APPROVED_PLAN", [], customer_area
        if entry.day_type != "WORKING":
            return entry, "NOT_WORKING_DAY", [], customer_area
        held = active_assigned_area_ids(self.db, user.id)
        authorised = [a for a in self._planned_areas(entry) if a in held]
        if not authorised:
            return entry, "AREA_NOT_AUTHORISED", [], customer_area
        if customer_area is None:
            return entry, "CUSTOMER_AREA_MISSING", authorised, None
        if customer_area not in authorised:
            return entry, "TOUR_AREA_MISMATCH", authorised, customer_area
        return entry, None, authorised, customer_area

    def check_visit(self, user: User, payload) -> None:
        """Raise a 422 when the visit does not follow today's approved Tour Plan. No-op when not enforced.

        An APPROVED deviation of the employee for today that covers the customer's area (same area, or the area's
        city when the deviation names only a city) lets the visit through; a pending one does not.
        """
        if not self.applies_to(user):
            return
        ctype = (payload.customer_type or "").strip().upper()
        if ctype == "HOSPITAL":
            return
        ref = resolve_customer_ref(
            ctype, doctor_id=payload.doctor_id, chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id, stockist_id=payload.stockist_id,
        )
        today = ist_today()
        entry, reason, authorised, customer_area = self._evaluate(user, today, ref)
        if reason is None:
            return
        if reason in DEVIATION_COVERS and self.covering_deviation(user.id, today, customer_area, approved_only=True):
            return
        messages = {
            "NO_APPROVED_PLAN": "You have no approved Tour Plan for today, so this visit cannot be submitted. "
                                "Please contact your Manager.",
            "AREA_NOT_AUTHORISED": "Today's area in your Tour Plan has not been authorised for you yet. "
                                   "Please contact your Admin.",
            "CUSTOMER_AREA_MISSING": "This customer has no area on record, so it cannot be matched to your approved "
                                     "Tour Plan. Please ask your Admin to set the customer's area.",
        }
        if reason == "NOT_WORKING_DAY":
            kind = {"WEEKLY_OFF": "a weekly off", "LEAVE": "leave", "MEETING": "a meeting day"}.get(
                entry.day_type, "a holiday")
            message = f"Today is marked as {kind} in your approved Tour Plan, so visits cannot be submitted."
        elif reason == "TOUR_AREA_MISMATCH":
            planned = ", ".join(_area_name(self.db, a) for a in authorised)
            message = (f"Your approved Tour Plan for today is {planned}. "
                       f"This customer belongs to {_area_name(self.db, customer_area)}. "
                       "You cannot submit this visit under today's approved Tour Plan.")
        else:
            message = messages[reason]
        self._refuse(user, today, ref, entry, reason, message)

    def plan_tags(self, user: User, day, payload) -> dict:
        """Tour Plan tags stored on a new visit (``dcr_visits``). Never raises and never blocks the visit.

        Same rules and reason codes as ``check_visit`` but for the visit's own date, and for every MR / Manager
        whether or not enforcement is on. Admin visits are not evaluated. Hospitals get the plan day and their area,
        but no on/off-plan verdict (they carry no area assignment). An off-plan visit is linked to the employee's
        deviation for that day that covers the customer's area (approved first, else pending).
        """
        ctype = (payload.customer_type or "").strip().upper()
        ref = resolve_customer_ref(
            ctype, doctor_id=payload.doctor_id, chemist_id=payload.chemist_id,
            hospital_id=payload.hospital_id, stockist_id=payload.stockist_id,
        )
        tags: dict = {"plan_entry_id": None, "visit_area_id": None, "is_off_plan": None, "off_plan_reason": None,
                      "deviation_id": None}
        tags["visit_area_id"] = self._hospital_area(ref) if ctype == "HOSPITAL" else self._customer_area(ref)
        role = user.role.code if user.role else ""
        if role in ADMIN_CODES or role not in ("MR", "MANAGER"):
            return tags
        if ctype == "HOSPITAL":
            entry = self._todays_entry(user.id, day)
            tags["plan_entry_id"] = entry.id if entry is not None else None
            return tags
        entry, reason, _, customer_area = self._evaluate(user, day, ref)
        tags["plan_entry_id"] = entry.id if entry is not None else None
        tags["is_off_plan"] = reason is not None
        tags["off_plan_reason"] = reason
        if reason in DEVIATION_COVERS:
            deviation = (self.covering_deviation(user.id, day, customer_area, approved_only=True)
                         or self.covering_deviation(user.id, day, customer_area, approved_only=False))
            tags["deviation_id"] = deviation.id if deviation is not None else None
        return tags

    def covering_deviation(self, user_id: int, day, customer_area: int | None, *, approved_only: bool):
        """The employee's deviation for ``day`` that covers ``customer_area``, or None."""
        if customer_area is None:
            return None
        area = self.db.get(Area, customer_area)
        statuses = ("APPROVED",) if approved_only else ("SUBMITTED", "APPROVED")
        q = self.db.query(RouteDeviation).filter(
            RouteDeviation.user_id == user_id, RouteDeviation.deviation_date == day,
            RouteDeviation.status.in_(statuses), RouteDeviation.is_active == True,  # noqa: E712
        ).order_by(RouteDeviation.id.desc())
        for d in q:
            if d.area_id == customer_area or (d.area_id is None and area is not None and d.city_id == area.city_id):
                return d
        return None

    # ------------------------------------------------------------------
    def _hospital_area(self, ref: tuple[str, int] | None) -> int | None:
        if ref is None or ref[0] != "HOSPITAL":
            return None
        row = self.db.get(Hospital, ref[1])
        return row.area_id if row is not None else None

    def _todays_entry(self, employee_id: int, day) -> TpPlanEntry | None:
        return (
            self.db.query(TpPlanEntry)
            .join(TpMonthlyPlan, TpMonthlyPlan.id == TpPlanEntry.plan_id)
            .filter(
                TpMonthlyPlan.employee_id == employee_id, TpMonthlyPlan.status == "APPROVED",
                TpMonthlyPlan.is_deleted == False,  # noqa: E712
                TpPlanEntry.work_date == day,
            )
            .first()
        )

    def _planned_areas(self, entry: TpPlanEntry) -> list[int]:
        """Every master area of the day: assigned areas plus the areas of APPROVED new-area requests."""
        rows = (self.db.query(TpEntryArea).filter(TpEntryArea.entry_id == entry.id)
                .order_by(TpEntryArea.sort_order, TpEntryArea.id).all())
        area_ids = [r.area_id for r in rows if r.area_id] if rows else ([entry.area_id] if entry.area_id else [])
        request_ids = ([r.area_request_id for r in rows if r.area_request_id] if rows
                       else ([entry.area_request_id] if entry.area_request_id else []))
        for req in self.db.query(TpAreaRequest).filter(TpAreaRequest.id.in_(request_ids or [0])):
            if req.status == "APPROVED" and req.area_id and req.area_id not in area_ids:
                area_ids.append(req.area_id)
        return area_ids

    def _customer_area(self, ref: tuple[str, int] | None) -> int | None:
        if ref is None or ref[0] not in _CUSTOMER_MODELS:
            return None
        model, _ = _CUSTOMER_MODELS[ref[0]]
        row = self.db.get(model, ref[1])
        return row.area_id if row is not None else None

    def _refuse(self, user: User, day, ref, entry, reason: str, message: str) -> None:
        values = {"employee_id": user.id, "activity_date": day, "reason_code": reason, "occurred_at": utc_now(),
                  "plan_entry_id": entry.id if entry is not None else None, "created_by": user.id}
        if ref is not None and ref[0] in _CUSTOMER_MODELS:
            values["customer_type"] = ref[0]
            values[_CUSTOMER_MODELS[ref[0]][1]] = ref[1]
        self.db.add(TpVisitRejection(**values))
        self.db.commit()  # keep the evidence even though the visit is refused
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=message, headers={"X-Error-Code": reason}
        )
