"""One server-side check for "may this user use this customer?", shared by visits, plans, follow-ups and lookups.

Order of the answers (so a caller learns nothing about other people's customers):

1. unknown or soft-deleted customer              -> 404
2. exists but outside the caller's creator scope -> 403   (``customers.scope``: MR own, Manager self + team, Admin all)
3. exists, in scope, but inactive (new work only) -> 409
"""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.customers.scope import in_scope, scope_for_user
from app.modules.users.models import User

# customer_type -> (model, request field that carries its id)
CUSTOMER_KINDS: dict[str, tuple[type, str]] = {
    "DOCTOR": (Doctor, "doctor_id"),
    "CHEMIST": (Chemist, "chemist_id"),
    "HOSPITAL": (Hospital, "hospital_id"),
    "STOCKIST": (Stockist, "stockist_id"),
}


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)


def resolve_customer_ref(
    customer_type: str | None,
    *,
    doctor_id: int | None = None,
    chemist_id: int | None = None,
    hospital_id: int | None = None,
    stockist_id: int | None = None,
) -> tuple[str, int] | None:
    """Return ``(CUSTOMER_TYPE, id)`` for a request, ``None`` when it names no customer id at all.

    A request that carries an id must carry exactly one, and it must be the id that goes with ``customer_type``.
    """
    supplied = {
        "doctor_id": doctor_id, "chemist_id": chemist_id, "hospital_id": hospital_id, "stockist_id": stockist_id,
    }
    present = {k: v for k, v in supplied.items() if v is not None}
    if not present:
        return None
    ctype = (customer_type or "").strip().upper()
    kind = CUSTOMER_KINDS.get(ctype)
    if kind is None:
        raise _bad_request("customer_type must be DOCTOR, CHEMIST, HOSPITAL or STOCKIST.")
    if set(present) != {kind[1]}:
        raise _bad_request(f"A {ctype.title()} record must be identified by {kind[1]} only.")
    return ctype, int(present[kind[1]])


def require_customer_access(
    db: Session, user: User, ctype: str, customer_id: int, *, for_new_work: bool
) -> None:
    """Raise 404 / 403 / 409 unless ``user`` may use customer ``customer_id`` of type ``ctype``."""
    model = CUSTOMER_KINDS[ctype][0]
    customer = db.get(model, customer_id)
    if customer is None or customer.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{ctype.title()} #{customer_id} not found")
    if not in_scope(customer, scope_for_user(db, user)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This customer was not added by you or your team.",
        )
    if for_new_work and not customer.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"{ctype.title()} #{customer_id} is inactive.",
        )


def require_customer_for_new_record(
    db: Session,
    user: User,
    customer_type: str | None,
    *,
    doctor_id: int | None = None,
    chemist_id: int | None = None,
    hospital_id: int | None = None,
    stockist_id: int | None = None,
) -> None:
    """Gate for creating a visit, plan or follow-up that points at a customer (no id = nothing to check)."""
    ref = resolve_customer_ref(
        customer_type,
        doctor_id=doctor_id, chemist_id=chemist_id, hospital_id=hospital_id, stockist_id=stockist_id,
    )
    if ref is not None:
        require_customer_access(db, user, ref[0], ref[1], for_new_work=True)
