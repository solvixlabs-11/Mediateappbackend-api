"""Server-side Tour Plan check for field visits.

Switched by the system setting ``tour_plan.enforcement`` (default OFF) and limited to the roles listed in
``tour_plan.enforcement_roles`` (default ``MR``). When it applies, a visit must follow the caller's APPROVED plan
entry for the server's business date (IST "today"; the client's date is never used):

* no approved plan / entry for today              -> ``NO_APPROVED_PLAN``
* the day is a weekly off or a holiday             -> ``NOT_WORKING_DAY``
* the customer has no area (or none is named)      -> ``CUSTOMER_AREA_MISSING`` (also logged for Admin review)
* the day's area is not (or no longer) assigned    -> ``AREA_NOT_AUTHORISED``
* the customer's area differs from the day's area  -> ``TOUR_AREA_MISMATCH``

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
from app.modules.customers.models import Chemist, Doctor, Stockist
from app.modules.employee_areas.service import active_assigned_area_ids
from app.modules.masters.models import Area
from app.modules.settings.service import SettingsService
from app.modules.tourplan.models import TpAreaRequest, TpMonthlyPlan, TpPlanEntry, TpVisitRejection
from app.modules.users.models import User

ENFORCEMENT_KEY = "tour_plan.enforcement"
ENFORCEMENT_ROLES_KEY = "tour_plan.enforcement_roles"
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

    def check_visit(self, user: User, payload) -> None:
        """Raise a 422 when the visit does not follow today's approved Tour Plan. No-op when not enforced."""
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
        entry = self._todays_entry(user.id, today)
        if entry is None:
            self._refuse(user, today, ref, None, "NO_APPROVED_PLAN",
                         "You have no approved Tour Plan for today, so this visit cannot be submitted. "
                         "Please contact your Manager.")
        if entry.day_type != "WORKING":
            kind = "a weekly off" if entry.day_type == "WEEKLY_OFF" else "a holiday"
            self._refuse(user, today, ref, entry, "NOT_WORKING_DAY",
                         f"Today is marked as {kind} in your approved Tour Plan, so visits cannot be submitted.")
        planned_area = self._planned_area(entry)
        if planned_area is None or planned_area not in active_assigned_area_ids(self.db, user.id):
            self._refuse(user, today, ref, entry, "AREA_NOT_AUTHORISED",
                         "Today's area in your Tour Plan has not been authorised for you yet. "
                         "Please contact your Admin.")
        customer_area = self._customer_area(ref)
        if customer_area is None:
            self._refuse(user, today, ref, entry, "CUSTOMER_AREA_MISSING",
                         "This customer has no area on record, so it cannot be matched to your approved Tour Plan. "
                         "Please ask your Admin to set the customer's area.")
        if customer_area != planned_area:
            self._refuse(
                user, today, ref, entry, "TOUR_AREA_MISMATCH",
                f"Your approved Tour Plan for today is {_area_name(self.db, planned_area)}. "
                f"This customer belongs to {_area_name(self.db, customer_area)}. "
                "You cannot submit this visit under today's approved Tour Plan.",
            )

    # ------------------------------------------------------------------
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

    def _planned_area(self, entry: TpPlanEntry) -> int | None:
        if entry.area_id:
            return entry.area_id
        if entry.area_request_id:
            req = self.db.get(TpAreaRequest, entry.area_request_id)
            if req is not None and req.status == "APPROVED":
                return req.area_id
        return None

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
