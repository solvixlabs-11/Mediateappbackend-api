"""Regression tests for the data-integrity audit bugs 4, 5, 6, 7, 10 and 11 (fixed 2026-12-22).

Bug 9 (admin delete/restore of visits) is covered in ``test_w7_features.py``.
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.attendance.models import Attendance
from app.modules.dcr.models import DcrVisit
from app.modules.leaves.models import LeaveBalance
from app.modules.users.models import User
from tests.auth_helpers import sign_in
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import SPOT, Team, _make, _visit, team  # noqa: F401
from tests.test_dcr_visit_plan_tags import _record, _tags, _todays_entry_id
from tests.test_tour_plan_v2 import API, _areas, _customer, _entry, _give, _plan_today


def punch_in(client: TestClient, headers: dict) -> None:
    res = client.post("/api/v1/attendance/check-in", headers=headers, json={
        "latitude": SPOT["latitude"], "longitude": SPOT["longitude"], "accuracy": 10.0,
        "client_uuid": uuid.uuid4().hex,
    })
    assert res.status_code in (201, 409), res.text


# ---------------------------------------------------------------- bug 4: one attendance per user per day
def test_database_allows_only_one_attendance_per_user_per_day(db_session: Session) -> None:
    user = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").first()
    day = dt.date(2031, 1, 6)
    db_session.add(Attendance(user_id=user.id, date=day, status="PRESENT"))
    db_session.flush()
    db_session.add(Attendance(user_id=user.id, date=day, status="PRESENT"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_database_allows_only_one_leave_balance_per_user_per_year(db_session: Session) -> None:
    user = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").first()
    db_session.add(LeaveBalance(user_id=user.id, year=2041))
    db_session.flush()
    db_session.add(LeaveBalance(user_id=user.id, year=2041))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


# ---------------------------------------------------------------- bug 5: no automatic (fake) punch-in
def test_visit_needs_a_punch_in_and_never_creates_attendance(client: TestClient, team: Team) -> None:
    cid = _customer(client, team.mr_a, None)
    res = _visit(client, team.mr_a, "DOCTOR", cid, punch_in_first=False)
    assert res.status_code == 409, res.text
    assert res.headers.get("X-Error-Code") == "PUNCH_IN_REQUIRED"
    with TestingSessionLocal() as db:
        assert db.query(Attendance).filter_by(user_id=team.id_a, date=ist_today()).count() == 0

    punch_in(client, team.mr_a)
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code == 201
    with TestingSessionLocal() as db:
        (att,) = db.query(Attendance).filter_by(user_id=team.id_a, date=ist_today()).all()
        assert att.remarks != "Auto check-in on DCR submit"


# ---------------------------------------------------------------- bug 6: no location = not verified
def test_visit_to_a_customer_without_location_is_not_verified(client: TestClient, team: Team) -> None:
    punch_in(client, team.mr_a)
    cid = _make(client, team.mr_a, "DOCTOR", latitude=None, longitude=None)
    res = _visit(client, team.mr_a, "DOCTOR", cid)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["is_geofence_verified"] is False
    assert body["distance_to_customer_meters"] is None

    located = _make(client, team.mr_a, "DOCTOR")  # same spot as the MR: still verified
    assert _visit(client, team.mr_a, "DOCTOR", located).json()["is_geofence_verified"] is True


# ---------------------------------------------------------------- bug 7: only the IST date is "today"
def test_visit_date_must_be_the_ist_date(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    punch_in(client, team.mr_a)
    cid = _customer(client, team.mr_a, None)
    utc_day = dt.datetime.utcnow().date()
    # Simulate 00:00-05:30 IST: the IST date is one day after the UTC date
    monkeypatch.setattr("app.modules.dcr.service.ist_today", lambda: utc_day + dt.timedelta(days=1))
    res = _visit(client, team.mr_a, "DOCTOR", cid, dcr_date=utc_day.isoformat())
    assert res.status_code == 422, res.text
    assert res.headers.get("X-Error-Code") == "VISIT_DATE_NOT_TODAY"


# ---------------------------------------------------------------- bug 10: leave balance
def _token(client: TestClient, email: str, password: str) -> dict:
    res = sign_in(client, email, password)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _apply(client: TestClient, headers: dict, start: dt.date, end: dt.date, days: float, kind: str = "CASUAL"):
    return client.post("/api/v1/leaves", headers=headers, json={
        "leave_type": kind, "start_date": start.isoformat(), "end_date": end.isoformat(),
        "days_count": days, "reason": "Family event", "client_uuid": uuid.uuid4().hex,
    })


def _decide(client: TestClient, headers: dict, approval_id: int, decision: str = "APPROVED"):
    return client.post(f"/api/v1/approvals/{approval_id}/decision", headers=headers,
                       json={"decision": decision, "comments": "ok"})


def _casual(client: TestClient, headers: dict, year: int) -> float:
    return client.get("/api/v1/leaves/balances", headers=headers, params={"year": year}).json()["casual_leave_balance"]


def test_server_counts_leave_days(client: TestClient) -> None:
    mr = _token(client, "mr@mediatehealthcare.com", "Mr@123")
    start = dt.date(2032, 3, 1)
    # A 3-day leave sent as "1 day" takes 3 days (calendar days, Sundays included)
    res = _apply(client, mr, start, start + dt.timedelta(days=2), 1.0)
    assert res.status_code == 201, res.text
    assert res.json()["days_count"] == 3.0
    # A one-day leave may be a half day
    res = _apply(client, mr, dt.date(2032, 3, 10), dt.date(2032, 3, 10), 0.5)
    assert res.json()["days_count"] == 0.5
    # A one-day leave sent as 5 days takes 1
    res = _apply(client, mr, dt.date(2032, 3, 12), dt.date(2032, 3, 12), 5.0)
    assert res.json()["days_count"] == 1.0


def test_pending_leaves_reserve_the_balance_and_approval_never_goes_below_zero(
    client: TestClient, db_session: Session
) -> None:
    mr = _token(client, "mr@mediatehealthcare.com", "Mr@123")
    mgr = _token(client, "manager@mediatehealthcare.com", "Manager@123")
    year = 2033
    assert _casual(client, mr, year) == 12.0

    first = _apply(client, mr, dt.date(year, 2, 1), dt.date(year, 2, 7), 7)  # 7 days, pending
    assert first.status_code == 201, first.text
    # 12 - 7 pending = 5 left: a 6-day leave is refused although the stored balance is still 12
    second = _apply(client, mr, dt.date(year, 3, 1), dt.date(year, 3, 6), 6)
    assert second.status_code == 400, second.text
    assert "pending" in second.json()["detail"]
    third = _apply(client, mr, dt.date(year, 4, 1), dt.date(year, 4, 5), 5)
    assert third.status_code == 201, third.text

    # Approval deducts the full days; when the balance cannot cover a leave, approval is refused (no cap at 0)
    assert _decide(client, mgr, first.json()["approval_request_id"]).status_code == 200
    assert _casual(client, mr, year) == 5.0
    user = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").first()
    bal = db_session.query(LeaveBalance).filter_by(user_id=user.id, year=year).one()
    bal.casual_leave_balance = 2.0  # e.g. an older approval outside this flow used the days
    db_session.commit()
    refused = _decide(client, mgr, third.json()["approval_request_id"])
    assert refused.status_code == 409, refused.text
    assert _casual(client, mr, year) == 2.0


def test_cancel_gives_back_exactly_what_was_deducted_once(client: TestClient) -> None:
    mr = _token(client, "mr@mediatehealthcare.com", "Mr@123")
    mgr = _token(client, "manager@mediatehealthcare.com", "Manager@123")
    year = 2034
    leave = _apply(client, mr, dt.date(year, 5, 4), dt.date(year, 5, 8), 1).json()
    assert leave["days_count"] == 5.0
    assert _decide(client, mgr, leave["approval_request_id"]).status_code == 200
    assert _casual(client, mr, year) == 7.0
    admin = _token(client, "admin@mediatehealthcare.com", "Admin@123")  # an MR cannot cancel (RBAC)
    assert client.post(f"/api/v1/leaves/{leave['id']}/cancel", headers=admin).status_code == 200
    assert _casual(client, mr, year) == 12.0  # back to the start, not above it
    assert client.post(f"/api/v1/leaves/{leave['id']}/cancel", headers=admin).status_code == 400
    assert _casual(client, mr, year) == 12.0


# ---------------------------------------------------------------- bug 11: removed plan day => off plan
def test_visits_of_a_removed_plan_day_become_off_plan(client: TestClient, team: Team) -> None:
    (a1,) = _areas(1)
    _give(client, team.admin, team.id_a, a1)
    punch_in(client, team.mr_a)
    today = ist_today()
    nxt = today + dt.timedelta(days=1)
    other = nxt if nxt.month == today.month else today - dt.timedelta(days=1)
    plan_id = _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    vid = _record(client, team.mr_a, _customer(client, team.mr_a, a1))
    assert _tags(vid) == (_todays_entry_id(plan_id), a1, False, None)

    assert client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={"remarks": "replan"}).status_code == 200
    put = client.put(f"{API}/admin/{team.id_a}/{today.year}/{today.month}", headers=team.admin,
                     json={"entries": [_entry(other.isoformat(), a1)], "remarks": "moved"})
    assert put.status_code == 200, put.text
    assert _tags(vid) == (None, a1, True, "NO_APPROVED_PLAN")
    with TestingSessionLocal() as db:
        assert db.get(DcrVisit, vid) is not None
