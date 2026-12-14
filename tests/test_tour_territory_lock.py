"""Regression tests: tour submission with territory-scoped cutoff locks.

Previously ``TourService.check_tour_lock`` read ``user.territory_id`` (a column that does not exist on ``User``),
so any tour submission raised ``AttributeError`` (HTTP 500) while a TERRITORY lock existed for that month.
A user's territories come from active ``UserTerritoryAssignment`` rows.
"""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.mixins import utc_now
from app.modules.approvals.models import ApprovalRequest
from app.modules.territories.models import Territory, UserTerritoryAssignment
from app.modules.tours.models import TourPlanLock, TourProgram
from app.modules.users.models import EmployeeProfile, Role, User
from tests.auth_helpers import sign_in
from tests.legacy_tours import legacy_tour

MONTH, YEAR = 3, 2031
OTHER_PWD = "Other@12345"


@dataclass
class Ctx:
    mr: User
    own_territory: Territory
    other_territory: Territory
    assignment: UserTerritoryAssignment
    other_mgr: User


def _payload(day: int = 3, title: str = "March Tour") -> dict[str, object]:
    return {
        "title": title,
        "start_date": date(YEAR, MONTH, day).isoformat(),
        "end_date": date(YEAR, MONTH, day + 1).isoformat(),
        "route_details": "Route A",
        "objectives": "Visits",
    }


def _add_lock(db: Session, scope: str, scope_id: int | None, admin_id: int) -> TourPlanLock:
    lock = TourPlanLock(
        scope=scope,
        scope_id=scope_id,
        month=MONTH,
        year=YEAR,
        financial_year="2030-2031",
        cutoff_date=date(YEAR, MONTH - 1, 25),
        status="LOCKED",
        reason="regression test",
        created_by_id=admin_id,
    )
    db.add(lock)
    db.commit()
    return lock


@pytest.fixture
def ctx(db_session: Session) -> Generator[Ctx, None, None]:
    mr = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").one()
    mgr_role = db_session.query(Role).filter(Role.code == "MANAGER").one()
    own = Territory(name="Lock Own", code="LCK-OWN", headquarters="HQ1")
    other = Territory(name="Lock Other", code="LCK-OTH", headquarters="HQ2")
    other_mgr = User(
        email="other.manager.lock@mediatehealthcare.com",
        hashed_password=hash_password(OTHER_PWD),
        full_name="Other Manager",
        phone="9500000771",
        role_id=mgr_role.id,
    )
    db_session.add_all([own, other, other_mgr])
    db_session.flush()
    other_mgr.registration_code = "MED6101"
    db_session.add(EmployeeProfile(user_id=other_mgr.id))
    assignment = UserTerritoryAssignment(user_id=mr.id, territory_id=own.id)
    db_session.add(assignment)
    db_session.commit()
    try:
        yield Ctx(mr, own, other, assignment, other_mgr)
    finally:
        db_session.rollback()
        db_session.query(TourPlanLock).filter(TourPlanLock.year == YEAR).delete()
        tour_ids = [t.id for t in db_session.query(TourProgram).filter(TourProgram.user_id == mr.id)
                    if t.start_date.year == YEAR]
        if tour_ids:
            db_session.query(ApprovalRequest).filter(
                ApprovalRequest.entity_type == "TOUR", ApprovalRequest.entity_id.in_(tour_ids)
            ).delete(synchronize_session=False)
            db_session.query(TourProgram).filter(TourProgram.id.in_(tour_ids)).delete(
                synchronize_session=False
            )
        db_session.query(UserTerritoryAssignment).filter(
            UserTerritoryAssignment.territory_id.in_([own.id, other.id])
        ).delete(synchronize_session=False)
        db_session.query(EmployeeProfile).filter(EmployeeProfile.user_id == other_mgr.id).delete()
        db_session.query(User).filter(User.id == other_mgr.id).delete()
        db_session.query(Territory).filter(Territory.id.in_([own.id, other.id])).delete(
            synchronize_session=False
        )
        db_session.commit()


def _admin_id(db: Session) -> int:
    return db.query(User).filter(User.email == "admin@mediatehealthcare.com").one().id


def test_mr_and_manager_can_no_longer_create_old_tours(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str], ctx: Ctx
) -> None:
    """Retired for the Monthly Tour Plan (/tour-plans); the lock rules below still guard the service."""
    assert client.post("/api/v1/tours", json=_payload(), headers=mr_headers).status_code == 403
    assert client.post("/api/v1/tours", json=_payload(), headers=mgr_headers).status_code == 403


def test_submission_without_any_lock(client: TestClient, mr_headers: dict[str, str], ctx: Ctx) -> None:
    res = legacy_tour(client, mr_headers, _payload())
    assert res.status_code == 201, res.text
    assert res.json()["user_id"] == ctx.mr.id


def test_territory_lock_on_assigned_territory_blocks_mr(
    client: TestClient, mr_headers: dict[str, str], ctx: Ctx, db_session: Session
) -> None:
    _add_lock(db_session, "TERRITORY", ctx.own_territory.id, _admin_id(db_session))
    res = legacy_tour(client, mr_headers, _payload())
    assert res.status_code == 400, res.text
    assert "TOUR_PLAN_LOCKED" in res.json()["detail"]


def test_territory_lock_on_other_territory_does_not_block(
    client: TestClient, mr_headers: dict[str, str], ctx: Ctx, db_session: Session
) -> None:
    _add_lock(db_session, "TERRITORY", ctx.other_territory.id, _admin_id(db_session))
    res = legacy_tour(client, mr_headers, _payload())
    assert res.status_code == 201, res.text


def test_territory_lock_ignored_after_unassignment(
    client: TestClient, mr_headers: dict[str, str], ctx: Ctx, db_session: Session
) -> None:
    _add_lock(db_session, "TERRITORY", ctx.own_territory.id, _admin_id(db_session))
    ctx.assignment.unassigned_at = utc_now()
    db_session.commit()
    res = legacy_tour(client, mr_headers, _payload())
    assert res.status_code == 201, res.text


def test_territory_lock_admin_override_requires_reason(
    client: TestClient, admin_headers: dict[str, str], ctx: Ctx, db_session: Session
) -> None:
    admin = db_session.query(User).filter(User.id == _admin_id(db_session)).one()
    db_session.add(UserTerritoryAssignment(user_id=admin.id, territory_id=ctx.own_territory.id))
    db_session.commit()
    _add_lock(db_session, "TERRITORY", ctx.own_territory.id, admin.id)
    blocked = client.post("/api/v1/tours", json=_payload(), headers=admin_headers)
    assert blocked.status_code == 400, blocked.text
    ok = client.post(
        "/api/v1/tours",
        json={**_payload(), "admin_override_reason": "Approved by management"},
        headers=admin_headers,
    )
    assert ok.status_code == 201, ok.text
    # tidy: admin assignment and its tour
    db_session.query(TourProgram).filter(TourProgram.user_id == admin.id).delete()
    db_session.commit()


def test_mr_and_manager_cannot_manage_locks(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str], ctx: Ctx
) -> None:
    body = {
        "scope": "TERRITORY",
        "scope_id": ctx.own_territory.id,
        "month": MONTH,
        "year": YEAR,
        "cutoff_date": f"{YEAR}-02-25",
    }
    assert client.post("/api/v1/tour-plan-locks", json=body, headers=mr_headers).status_code == 403
    assert client.post("/api/v1/tour-plan-locks", json=body, headers=mgr_headers).status_code == 403


def test_tour_ownership_scoping(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str], ctx: Ctx
) -> None:
    created = legacy_tour(client, mr_headers, _payload(day=10))
    assert created.status_code == 201, created.text
    tour_id = created.json()["id"]

    # Owner and the MR's assigned manager can read it.
    assert client.get(f"/api/v1/tours/{tour_id}", headers=mr_headers).status_code == 200
    assert client.get(f"/api/v1/tours/{tour_id}", headers=mgr_headers).status_code == 200

    # A manager with no assignment to this MR must not (404, not 403 — no existence leak).
    login = sign_in(client, ctx.other_mgr.email, OTHER_PWD)
    assert login.status_code == 200, login.text
    other_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get(f"/api/v1/tours/{tour_id}", headers=other_headers).status_code == 404
    listed = client.get("/api/v1/tours", headers=other_headers)
    assert listed.status_code == 200
    assert tour_id not in [t["id"] for t in listed.json()]
