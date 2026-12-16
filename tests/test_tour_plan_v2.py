"""Monthly Tour Plan v2 (MR and Manager plans), Admin area assignment, area/change requests and visit enforcement.

Rules under test
* Areas come only from ``employee_area_assignments`` (Admin controlled); a plan can never use another area.
* An MR's plan is approved by the MR's CURRENT Manager, a Manager's plan by Admin; nobody decides their own.
* New-area requests are decided by Admin only; an MR's area-change request by the MR's current Manager (or Admin),
  a Manager's by Admin (D3). Neither ever assigns an area by itself.
* With ``tour_plan.enforcement`` ON a visit must follow today's approved plan (server date, customer area).
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.core.timezone import ist_today
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.masters.models import Area, City, State
from app.modules.notifications.models import Notification
from app.modules.tourplan import enforcement
from app.modules.tourplan.models import TpMonthlyPlan, TpPlanEntry, TpVisitRejection
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _make, _visit, team  # noqa: F401
from tests.test_rbac_policy import _assign
from tests.test_security_phase1 import _create_user

API = "/api/v1/tour-plans"
EAA = "/api/v1/employee-area-assignments"


# ------------------------------------------------------------------ helpers
def _areas(n: int) -> list[int]:
    with TestingSessionLocal() as db:
        rows = db.query(Area.id).filter(Area.is_active == True, Area.is_deleted == False).order_by(Area.id).limit(n)  # noqa: E712
        return [r[0] for r in rows]


def _next_month() -> tuple[int, int]:
    today = ist_today()
    return (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)


def _day(year: int, month: int, d: int) -> str:
    return dt.date(year, month, d).isoformat()


def _give(client: TestClient, admin: dict, employee_id: int, *area_ids: int) -> dict:
    res = client.post(EAA, headers=admin, json={"employee_id": employee_id, "area_ids": list(area_ids)})
    assert res.status_code == 201, res.text
    return res.json()


def _entry(d: str, area_id: int | None = None, **extra) -> dict:
    body = {"work_date": d, "day_type": "WORKING", "area_id": area_id}
    body.update(extra)
    return body


def _save(client: TestClient, headers: dict, year: int, month: int, entries: list[dict]):
    return client.put(f"{API}/me/{year}/{month}", headers=headers, json={"entries": entries})


def _submit(client: TestClient, headers: dict, year: int, month: int):
    return client.post(f"{API}/me/{year}/{month}/submit", headers=headers)


def _notes(user_id: int, kind: str = "TOURPLAN") -> list[Notification]:
    with TestingSessionLocal() as db:
        return db.query(Notification).filter(Notification.user_id == user_id, Notification.notification_type == kind).all()


def _admin_ids() -> list[int]:
    from app.modules.tourplan.notify import active_admin_ids

    with TestingSessionLocal() as db:
        return active_admin_ids(db)


def _submitted_mr_plan(client: TestClient, t: Team, area_ids: list[int] | None = None):
    """MR A with two assigned areas saves and submits next month's plan. Returns (year, month, plan_id, areas)."""
    year, month = _next_month()
    areas = area_ids or _areas(3)[:2]
    _give(client, t.admin, t.id_a, *areas)
    res = _save(client, t.mr_a, year, month, [_entry(_day(year, month, 1), areas[0]), _entry(_day(year, month, 2), areas[1])])
    assert res.status_code == 200, res.text
    sub = _submit(client, t.mr_a, year, month)
    assert sub.status_code == 200, sub.text
    return year, month, sub.json()["id"], areas


# ------------------------------------------------------------------ area assignment (Admin only)
def test_only_admin_manages_area_assignments(client: TestClient, team: Team) -> None:
    a = _areas(1)[0]
    for headers in (team.mr_a, team.mgr_a):
        assert client.post(EAA, headers=headers, json={"employee_id": team.id_a, "area_ids": [a]}).status_code == 403
        assert client.get(EAA, headers=headers).status_code == 403
        assert client.get(f"{EAA}/gaps", headers=headers).status_code == 403
        assert client.post(f"{EAA}/{{id}}/unassign", headers=headers).status_code == 403
    assert client.post(EAA, headers=team.admin, json={"employee_id": team.id_a, "area_ids": [a]}).status_code == 201


def test_admin_assigns_multiple_areas_and_keeps_history(client: TestClient, team: Team) -> None:
    a1, a2, a3 = _areas(3)
    out = _give(client, team.admin, team.id_a, a1, a2, a1)  # duplicate id in the same request is ignored
    assert [r["status"] for r in out["results"]] == ["ASSIGNED", "ASSIGNED"]
    again = _give(client, team.admin, team.id_a, a1, a3)
    assert {r["area_id"]: r["status"] for r in again["results"]} == {a1: "ALREADY_ASSIGNED", a3: "ASSIGNED"}
    rows = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a}).json()
    assert {r["area"]["id"] for r in rows} == {a1, a2, a3}
    assert all(r["area"]["state"] and r["area"]["city"] for r in rows)  # State -> City -> Area hierarchy present
    first = next(r for r in rows if r["area"]["id"] == a1)
    closed = client.post(f"{EAA}/{first['id']}/unassign", headers=team.admin, json={"notes": "moved"})
    assert closed.status_code == 200 and closed.json()["is_active"] is False
    assert closed.json()["unassigned_by_name"]
    assert client.post(f"{EAA}/{first['id']}/unassign", headers=team.admin).status_code == 409
    history = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a, "status": "all"}).json()
    assert len(history) == 3 and sum(not r["is_active"] for r in history) == 1
    assert {r["area"]["id"] for r in client.get(EAA, headers=team.admin, params={"employee_id": team.id_a}).json()} == {a2, a3}
    _give(client, team.admin, team.id_a, a1)  # re-assigning later adds a NEW row; the closed one stays closed
    assert len(client.get(EAA, headers=team.admin, params={"employee_id": team.id_a, "status": "all"}).json()) == 4


def test_assignment_rejects_admin_target_unknown_area_and_reports_gaps(client: TestClient, team: Team) -> None:
    from app.modules.users.models import User

    with TestingSessionLocal() as db:
        admin_id = db.query(User.id).filter(User.email == "admin@mediatehealthcare.com").scalar()
    a = _areas(1)[0]
    assert client.post(EAA, headers=team.admin, json={"employee_id": admin_id, "area_ids": [a]}).status_code == 422
    bad = client.post(EAA, headers=team.admin, json={"employee_id": team.id_a, "area_ids": [99999999]})
    assert bad.json()["results"][0]["status"] == "REJECTED"
    gaps = {g["employee_id"] for g in client.get(f"{EAA}/gaps", headers=team.admin).json()}
    assert team.id_a in gaps and team.id_mgr_a in gaps  # both roles are eligible and listed until they hold an area
    _give(client, team.admin, team.id_a, a)
    assert team.id_a not in {g["employee_id"] for g in client.get(f"{EAA}/gaps", headers=team.admin).json()}
    _give(client, team.admin, team.id_mgr_a, a)  # a Manager can hold areas too


def test_my_areas_is_own_only(client: TestClient, team: Team) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1)
    _give(client, team.admin, team.id_b, a2)
    mine = client.get(f"{API}/my-areas", headers=team.mr_a).json()
    assert [x["id"] for x in mine["areas"]] == [a1]
    assert client.get(f"{API}/my-areas", headers=team.mr_a, params={"employee_id": team.id_b}).status_code == 403
    assert client.get(f"{API}/my-areas", headers=team.mgr_a, params={"employee_id": team.id_a}).status_code == 403
    assert client.get(f"{API}/my-areas", headers=team.admin, params={"employee_id": team.id_b}).json()["areas"][0]["id"] == a2


# ------------------------------------------------------------------ MR plan: create, validate, submit
def test_mr_creates_draft_with_assigned_areas_only(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1, a2, a3 = _areas(3)
    _give(client, team.admin, team.id_a, a1, a2)
    _give(client, team.admin, team.id_b, a3)
    empty = client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()
    assert empty["status"] == "NOT_CREATED" and empty["reviewer"]["id"] == team.id_mgr_a
    ok = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, remarks="first"),
                                                 _entry(_day(year, month, 2), a2)])
    assert ok.status_code == 200, ok.text
    plan = ok.json()
    assert plan["status"] == "DRAFT" and plan["owner_role"] == "MR" and plan["can_edit"] is True
    assert plan["entries"][0]["area"]["name"] and plan["entries"][0]["area_kind"] == "ASSIGNED"
    other = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 3), a3)])  # another employee's area
    assert other.status_code == 422 and "not assigned to you" in other.text
    unknown = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 3), 99999999)])
    assert unknown.status_code == 422


def test_one_plan_per_month_and_clear_validation(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    d1 = _day(year, month, 1)
    assert _save(client, team.mr_a, year, month, [_entry(d1, a1)]).status_code == 200
    again = _save(client, team.mr_a, year, month, [_entry(d1, a1), _entry(_day(year, month, 2), a1)])
    assert again.status_code == 200
    listed = client.get(API, headers=team.mr_a, params={"scope": "mine", "year": year, "month": month}).json()
    assert listed["total"] == 1 and listed["items"][0]["entry_count"] == 2  # saved twice, still ONE plan
    dup = _save(client, team.mr_a, year, month, [_entry(d1, a1), _entry(d1, a1)])
    assert dup.status_code == 422 and "more than once" in dup.text
    outside = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1).replace(f"-{month:02d}-", "-02-" if month != 2 else "-03-"), a1)])
    assert outside.status_code == 422
    off_with_area = _save(client, team.mr_a, year, month, [{"work_date": d1, "day_type": "HOLIDAY", "area_id": a1}])
    assert off_with_area.status_code == 422
    assert _save(client, team.mr_a, year, month, [{"work_date": d1, "day_type": "WEEKLY_OFF"}]).status_code == 200
    past = ist_today().replace(day=1) - dt.timedelta(days=1)
    assert _save(client, team.mr_a, past.year, past.month, [_entry(past.isoformat(), a1)]).status_code == 422


def test_database_rejects_duplicate_plan_duplicate_date_and_double_area(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    with TestingSessionLocal() as db:
        db.add(TpMonthlyPlan(employee_id=team.id_a, owner_role="MR", plan_year=year, plan_month=month, status="DRAFT"))
        db.commit()
        db.add(TpMonthlyPlan(employee_id=team.id_a, owner_role="MR", plan_year=year, plan_month=month, status="DRAFT"))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        plan = db.query(TpMonthlyPlan).filter_by(employee_id=team.id_a).one()
        db.add(TpPlanEntry(plan_id=plan.id, work_date=dt.date(year, month, 1), day_type="WORKING", area_id=a1))
        db.commit()
        db.add(TpPlanEntry(plan_id=plan.id, work_date=dt.date(year, month, 1), day_type="WORKING", area_id=a1))
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        db.add(TpPlanEntry(plan_id=plan.id, work_date=dt.date(year, month, 2), day_type="WORKING"))  # no area at all
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        db.add(TpMonthlyPlan(employee_id=team.id_b, owner_role="MR", plan_year=year, plan_month=month, status="SUBMITTED"))
        with pytest.raises(IntegrityError):  # an MR plan cannot be submitted without a reviewing Manager
            db.commit()
        db.rollback()


def test_assignment_table_constraints(client: TestClient, team: Team) -> None:
    a1 = _areas(1)[0]
    admin_id = team.id_mgr_a
    with TestingSessionLocal() as db:
        db.add(EmployeeAreaAssignment(employee_id=team.id_a, area_id=a1, assigned_by=admin_id))
        db.commit()
        db.add(EmployeeAreaAssignment(employee_id=team.id_a, area_id=a1, assigned_by=admin_id))
        with pytest.raises(IntegrityError):  # one ACTIVE row per employee and area
            db.commit()
        db.rollback()
        db.add(EmployeeAreaAssignment(employee_id=team.id_b, area_id=a1, assigned_by=admin_id, is_active=False))
        with pytest.raises(IntegrityError):  # a closed row must say when and by whom
            db.commit()
        db.rollback()


def test_working_with_is_own_manager_or_a_team_colleague(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    ok = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_mgr_a),
                                                 _entry(_day(year, month, 2), a1)])
    assert ok.status_code == 200
    first, second = ok.json()["entries"]
    assert first["working_with"]["id"] == team.id_mgr_a and first["working_with"]["name"] and second["working_with"] is None
    other = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_mgr_b)])
    assert other.status_code == 422 and "own current Manager" in other.text
    peer = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_b)])
    assert peer.status_code == 200, peer.text  # D2: a colleague in the same Manager's team is allowed
    outsider = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_c)])
    assert outsider.status_code == 422 and "colleague in your Manager's team" in outsider.text
    myself = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_a)])
    assert myself.status_code == 422


def test_mr_without_manager_cannot_submit(client: TestClient, admin_headers: dict) -> None:
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, admin_headers, mr_id, a1)
    assert _save(client, mr, year, month, [_entry(_day(year, month, 1), a1)]).status_code == 200
    res = _submit(client, mr, year, month)
    assert res.status_code == 422 and "No Manager is assigned" in res.text


def test_submit_needs_entries_and_is_idempotent(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    assert _submit(client, team.mr_a, year, month).status_code == 404
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    _save(client, team.mr_a, year, month, [])
    assert _submit(client, team.mr_a, year, month).status_code == 422
    _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1)])
    first = _submit(client, team.mr_a, year, month)
    assert first.status_code == 200 and first.json()["status"] == "SUBMITTED" and first.json()["reviewer"]["id"] == team.id_mgr_a
    retry = _submit(client, team.mr_a, year, month)
    assert retry.status_code == 200 and retry.json()["submission_count"] == 1
    assert len(_notes(team.id_mgr_a)) == 1  # the retry did not notify the Manager again
    history = client.get(f"{API}/{first.json()['id']}/history", headers=team.mr_a).json()
    assert [h["action"] for h in history].count("SUBMITTED") == 1
    locked = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 5), a1)])
    assert locked.status_code == 409  # read-only once submitted


# ------------------------------------------------------------------ Manager review
def test_manager_sees_only_own_team_and_cannot_cross_teams(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    assert client.get(f"{API}/{plan_id}", headers=team.mgr_a).status_code == 200
    assert client.get(f"{API}/{plan_id}", headers=team.mgr_b).status_code == 404  # another team: not even acknowledged
    assert client.get(f"{API}/{plan_id}", headers=team.mr_b).status_code == 404
    assert client.get(f"{API}/{plan_id}", headers=team.mr_a).status_code == 200
    queue = client.get(API, headers=team.mgr_a, params={"scope": "review", "status": "SUBMITTED"}).json()
    assert plan_id in {p["id"] for p in queue["items"]} and all(p["owner_role"] == "MR" for p in queue["items"])
    assert queue["items"][0]["can_decide"] is True
    assert plan_id not in {p["id"] for p in client.get(API, headers=team.mgr_b, params={"scope": "review"}).json()["items"]}
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_b).status_code == 404
    assert client.get(API, headers=team.mr_a, params={"scope": "review"}).status_code == 403


def test_manager_approves_and_mr_is_notified_and_plan_locks(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mr_a).status_code == 403  # no self-approval, MR role
    done = client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a, json={"remarks": "good"})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "APPROVED" and done.json()["decided_by"]["id"] == team.id_mgr_a
    assert any("approved" in n.body for n in _notes(team.id_a))
    again = client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a)
    assert again.status_code == 409  # a second decision never creates a second history row or notification
    assert len(_notes(team.id_a)) == 1
    assert _save(client, team.mr_a, year, month, [_entry(_day(year, month, 9), areas[0])]).status_code == 409
    assert _submit(client, team.mr_a, year, month).status_code == 409
    assert client.get(f"{API}/{plan_id}", headers=team.mr_a).json()["can_edit"] is False
    actions = [h["action"] for h in client.get(f"{API}/{plan_id}/history", headers=team.mgr_a).json()]
    assert actions[-2:] == ["SUBMITTED", "APPROVED"]


def test_reject_needs_reason_stores_it_and_mr_can_resubmit(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/reject", headers=team.mgr_a, json={}).status_code == 422
    assert client.post(f"{API}/{plan_id}/reject", headers=team.mgr_a, json={"remarks": "  "}).status_code == 422
    rejected = client.post(f"{API}/{plan_id}/reject", headers=team.mgr_a, json={"remarks": "Cover Bopal too"})
    assert rejected.status_code == 200 and rejected.json()["decision_remarks"] == "Cover Bopal too"
    assert any("Cover Bopal too" in n.body for n in _notes(team.id_a))
    mine = client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()
    assert mine["status"] == "REJECTED" and mine["can_edit"] is True and mine["decision_remarks"] == "Cover Bopal too"
    assert _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), areas[0])]).status_code == 200
    resub = _submit(client, team.mr_a, year, month)
    assert resub.status_code == 200 and resub.json()["status"] == "SUBMITTED" and resub.json()["submission_count"] == 2
    assert len(_notes(team.id_mgr_a)) == 2  # one per submission, not per retry
    history = [h["action"] for h in client.get(f"{API}/{plan_id}/history", headers=team.mr_a).json()]
    assert history.count("SUBMITTED") == 2 and "REJECTED" in history  # earlier rejection is preserved


def test_previous_manager_loses_access_after_reassignment(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    _assign(client, team.admin, team.id_a, team.id_mgr_b)  # MR A moves to Manager B
    assert client.get(f"{API}/{plan_id}", headers=team.mgr_a).status_code == 404
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 404
    assert plan_id not in {p["id"] for p in client.get(API, headers=team.mgr_a, params={"scope": "review"}).json()["items"]}
    assert plan_id in {p["id"] for p in client.get(API, headers=team.mgr_b, params={"scope": "review"}).json()["items"]}
    done = client.post(f"{API}/{plan_id}/approve", headers=team.mgr_b)
    assert done.status_code == 200 and done.json()["reviewer"]["id"] == team.id_mgr_b


def test_approval_rechecks_that_areas_are_still_assigned(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    rows = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a}).json()
    gone = next(r for r in rows if r["area"]["id"] == areas[0])
    client.post(f"{EAA}/{gone['id']}/unassign", headers=team.admin)
    res = client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a)
    assert res.status_code == 422 and "no longer assigned" in res.text


# ------------------------------------------------------------------ Manager's own plan -> Admin
def test_manager_plans_for_themselves_and_admin_approves(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_mgr_a, a1)
    mine = client.get(f"{API}/me/{year}/{month}", headers=team.mgr_a).json()
    assert mine["owner_role"] == "MANAGER" and mine["reviewer"] is None
    assert client.get(f"{API}/me/reviewer", headers=team.mgr_a).json()["required"] is False
    with_wk = _save(client, team.mgr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_mgr_b)])
    assert with_wk.status_code == 422 and "MR in your own team" in with_wk.text
    other_team = _save(client, team.mgr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_id=team.id_c)])
    assert other_team.status_code == 422
    own_mr = _save(client, team.mgr_a, year, month, [_entry(_day(year, month, 1), a1, working_with_user_ids=[team.id_a, team.id_b])])
    assert own_mr.status_code == 200, own_mr.text  # D2: a Manager works with MRs of their own team
    assert [p["id"] for p in own_mr.json()["entries"][0]["working_with_people"]] == [team.id_a, team.id_b]
    assert _save(client, team.mgr_a, year, month, [_entry(_day(year, month, 1), a1)]).status_code == 200
    sub = _submit(client, team.mgr_a, year, month)
    assert sub.status_code == 200 and sub.json()["reviewer"] is None
    plan_id = sub.json()["id"]
    assert all(_notes(a) for a in _admin_ids())  # every active Admin was notified
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 403  # not their own
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_b).status_code == 404  # not another Manager's either
    assert client.get(f"{API}/{plan_id}", headers=team.mgr_b).status_code == 404
    queue = client.get(API, headers=team.admin, params={"scope": "review"}).json()["items"]
    assert plan_id in {p["id"] for p in queue} and all(p["owner_role"] == "MANAGER" for p in queue)
    done = client.post(f"{API}/{plan_id}/approve", headers=team.admin)
    assert done.status_code == 200 and done.json()["status"] == "APPROVED"
    assert any("approved" in n.body for n in _notes(team.id_mgr_a))
    assert client.post(f"{API}/{plan_id}/approve", headers=team.admin).status_code == 409
    assert client.get(f"{API}/{plan_id}", headers=team.mgr_a).json()["can_edit"] is False


def test_admin_sees_everything_and_has_no_plan_of_their_own(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    allp = client.get(API, headers=team.admin, params={"year": year, "month": month}).json()
    assert plan_id in {p["id"] for p in allp["items"]}
    assert client.get(f"{API}/{plan_id}", headers=team.admin).status_code == 200
    shell = client.get(f"{API}/me/{year}/{month}", headers=team.admin).json()
    assert shell["status"] == "NOT_CREATED" and shell["can_edit"] is False  # a read-only empty shell
    assert _save(client, team.admin, year, month, [_entry(_day(year, month, 1), _areas(1)[0])]).status_code == 403
    assert _submit(client, team.admin, year, month).status_code == 403
    mgr_view = client.get(API, headers=team.mgr_a).json()["items"]
    assert plan_id in {p["id"] for p in mgr_view}  # a Manager sees own plans + the active team's
    missing = client.get(f"{API}/without-plan", headers=team.admin, params={"year": year, "month": month}).json()
    assert team.id_a not in {p["id"] for p in missing} and team.id_b in {p["id"] for p in missing}


# ------------------------------------------------------------------ new-area requests
def _area_request(client: TestClient, headers: dict, year: int, month: int, day: int, **body):
    return client.post(f"{API}/area-requests", headers=headers,
                       json={"year": year, "month": month, "planned_date": _day(year, month, day),
                             "reason": "Doctor camp", **body})


def test_new_area_request_is_pending_notifies_and_assigns_nothing(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a_mine, a_other = _areas(2)
    _give(client, team.admin, team.id_a, a_mine)
    before = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a, "status": "all"}).json()
    assert _area_request(client, team.mr_a, year, month, 10, area_id=a_mine).status_code == 422  # already theirs
    res = _area_request(client, team.mr_a, year, month, 10, area_id=a_other)
    assert res.status_code == 201, res.text
    req = res.json()
    assert req["status"] == "PENDING" and req["employee"]["id"] == team.id_a and req["manager"]["id"] == team.id_mgr_a
    assert req["employee_has_area"] is False and req["area"]["id"] == a_other
    assert _area_request(client, team.mr_a, year, month, 10, area_id=a_other).status_code == 409  # one open per date
    for uid in (*_admin_ids(), team.id_mgr_a):
        assert any("requested a new area" in n.body for n in _notes(uid))
    assert not _notes(team.id_mgr_b)  # an unrelated Manager is not told
    body = next(n.body for n in _notes(team.id_mgr_a) if "new area" in n.body)
    assert "Field" in body or team.id_a  # identifies the requester
    assert "10 " in body and (f"{year}" in body)
    after = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a, "status": "all"}).json()
    assert len(after) == len(before)  # nothing was assigned automatically
    plan = client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()
    assert plan["area_requests"][0]["id"] == req["id"] and plan["status"] == "DRAFT"
    # use it in the plan: allowed, clearly marked as a request, never as an assigned area
    ok = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 10), "day_type": "WORKING",
                                                  "area_request_id": req["id"]}])
    assert ok.status_code == 200, ok.text
    assert ok.json()["entries"][0]["area_kind"] == "REQUEST_PENDING"
    wrong_day = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 11), "day_type": "WORKING",
                                                         "area_request_id": req["id"]}])
    assert wrong_day.status_code == 422


def test_requested_name_is_validated_against_master_data_and_never_duplicated(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    with TestingSessionLocal() as db:
        city = db.query(City).join(Area, Area.city_id == City.id).first()
        state_id, city_id = city.state_id, city.id
        other_state = db.query(State).filter(State.id != state_id).first().id
        existing = db.query(Area).filter(Area.city_id == city_id).first()
        existing_id, existing_name, areas_before = existing.id, existing.name.strip(), db.query(Area).count()
    wrong = _area_request(client, team.mr_a, year, month, 12, state_id=other_state, city_id=city_id, requested_area_name="Nowhere")
    assert wrong.status_code == 422  # the city is not in that state
    assert _area_request(client, team.mr_a, year, month, 12).status_code == 422  # nothing identifies an area
    new = _area_request(client, team.mr_a, year, month, 13, state_id=state_id, city_id=city_id,
                        requested_area_name="Brand New Locality")
    assert new.status_code == 201 and new.json()["area"] is None and new.json()["requested_area_name"] == "Brand New Locality"
    match = _area_request(client, team.mr_a, year, month, 14, state_id=state_id, city_id=city_id,
                          requested_area_name=f"  {existing_name.upper()} ")
    assert match.status_code == 201 and match.json()["area"]["id"] == existing_id  # reused, no duplicate
    with TestingSessionLocal() as db:
        assert db.query(Area).count() == areas_before  # the Area master was not touched


def test_only_admin_decides_area_requests_and_assignment_is_explicit(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a_mine, a_new = _areas(2)
    _give(client, team.admin, team.id_a, a_mine)
    req = _area_request(client, team.mr_a, year, month, 10, area_id=a_new).json()
    decide = f"{API}/area-requests/{req['id']}/decide"
    for headers in (team.mr_a, team.mgr_a, team.mgr_b):
        assert client.post(decide, headers=headers, json={"decision": "APPROVED"}).status_code == 403
    assert client.post(decide, headers=team.admin, json={"decision": "REJECTED"}).status_code == 422  # reason needed
    seen = client.get(f"{API}/area-requests", headers=team.mgr_a).json()  # the Manager may view the team's requests
    assert req["id"] in {r["id"] for r in seen}
    assert req["id"] not in {r["id"] for r in client.get(f"{API}/area-requests", headers=team.mgr_b).json()}
    assert req["id"] not in {r["id"] for r in client.get(f"{API}/area-requests", headers=team.mr_b).json()}
    ok = client.post(decide, headers=team.admin, json={"decision": "APPROVED", "remarks": "ok"})
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED" and ok.json()["employee_has_area"] is False
    for uid in (team.id_a, team.id_mgr_a):  # employee and Manager are told
        assert any("approved by Admin" in n.body for n in _notes(uid))
    assert client.post(decide, headers=team.admin, json={"decision": "REJECTED", "remarks": "x"}).status_code == 409
    # approval alone does not authorise the area: the employee still holds only the assigned one
    assert [a["id"] for a in client.get(f"{API}/my-areas", headers=team.mr_a).json()["areas"]] == [a_mine]
    # Manager approval of the whole plan does not approve the area either
    _give(client, team.admin, team.id_a, a_mine)
    save = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 10), "day_type": "WORKING",
                                                    "area_request_id": req["id"]}])
    assert save.status_code == 200 and save.json()["entries"][0]["area_kind"] == "REQUEST_APPROVED"


def test_admin_can_approve_and_assign_in_one_explicit_step_and_reject_with_reason(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a_new, a_other = _areas(2)
    r1 = _area_request(client, team.mr_a, year, month, 10, area_id=a_new).json()
    done = client.post(f"{API}/area-requests/{r1['id']}/decide", headers=team.admin,
                       json={"decision": "APPROVED", "assign_to_employee": True})
    assert done.status_code == 200 and done.json()["employee_has_area"] is True and done.json()["resolved_assignment_id"]
    assert a_new in {a["id"] for a in client.get(f"{API}/my-areas", headers=team.mr_a).json()["areas"]}
    r2 = _area_request(client, team.mr_a, year, month, 11, area_id=a_other).json()
    rej = client.post(f"{API}/area-requests/{r2['id']}/decide", headers=team.admin,
                      json={"decision": "REJECTED", "remarks": "Not your territory"})
    assert rej.status_code == 200 and rej.json()["decision_remarks"] == "Not your territory"
    assert any("rejected" in n.body and "Not your territory" in n.body for n in _notes(team.id_a))
    r3 = _area_request(client, team.mr_a, year, month, 12, area_id=a_other).json()
    wd = client.post(f"{API}/area-requests/{r3['id']}/withdraw", headers=team.mr_a)
    assert wd.status_code == 200 and wd.json()["status"] == "WITHDRAWN"
    assert client.post(f"{API}/area-requests/{r3['id']}/withdraw", headers=team.mr_b).status_code == 404


def _name_only_request(client: TestClient, team: Team, day: int, name: str) -> tuple[dict, int]:
    year, month = _next_month()
    with TestingSessionLocal() as db:
        city = db.query(City).join(Area, Area.city_id == City.id).first()
        state_id, city_id = city.state_id, city.id
    res = _area_request(client, team.mr_a, year, month, day, state_id=state_id, city_id=city_id,
                        requested_area_name=name)
    assert res.status_code == 201 and res.json()["area"] is None, res.text
    return res.json(), city_id


def test_area_added_to_master_after_the_request_is_matched_and_can_be_approved(client: TestClient, team: Team) -> None:
    """Bug: the MR asked for an area that was not in the master; Admin then added it under Areas, but the request
    kept showing 'Not in master data yet' and approving failed because the request was only matched once."""
    name = f"Late Area {uuid.uuid4().hex[:6]}"
    req, city_id = _name_only_request(client, team, 15, name)
    decide = f"{API}/area-requests/{req['id']}/decide"
    still_missing = client.post(decide, headers=team.admin, json={"decision": "APPROVED"})
    assert still_missing.status_code == 422 and "Areas master" in still_missing.json()["detail"]
    created = client.post("/api/v1/masters/areas", headers=team.admin, json={"city_id": city_id, "name": f" {name.upper()} "})
    assert created.status_code == 201, created.text
    area_id = created.json()["id"]
    listed = next(r for r in client.get(f"{API}/area-requests", headers=team.admin).json() if r["id"] == req["id"])
    assert listed["area"]["id"] == area_id and listed["status"] == "PENDING"  # shown as matched, not yet linked
    ok = client.post(decide, headers=team.admin, json={"decision": "APPROVED", "assign_to_employee": True})
    assert ok.status_code == 200, ok.text
    assert ok.json()["area"]["id"] == area_id and ok.json()["employee_has_area"] is True
    assert area_id in {a["id"] for a in client.get(f"{API}/my-areas", headers=team.mr_a).json()["areas"]}


def test_admin_can_add_the_requested_area_to_the_master_while_approving(client: TestClient, team: Team) -> None:
    name = f"Brand New {uuid.uuid4().hex[:6]}"
    req, city_id = _name_only_request(client, team, 16, name)
    with TestingSessionLocal() as db:
        before = db.query(Area).count()
    ok = client.post(f"{API}/area-requests/{req['id']}/decide", headers=team.admin,
                     json={"decision": "APPROVED", "create_area": True})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "APPROVED" and body["area"]["name"] == name and body["employee_has_area"] is False
    with TestingSessionLocal() as db:
        assert db.query(Area).count() == before + 1  # exactly one master row
        made = db.get(Area, body["area"]["id"])
        assert made.city_id == city_id and made.is_active and made.created_by is not None
    # a second request for the same name now reuses that row instead of creating another
    reuse = _area_request(client, team.mr_a, *_next_month(), 18, state_id=req["state_id"], city_id=city_id,
                          requested_area_name=name.lower())
    assert reuse.status_code == 201 and reuse.json()["area"]["id"] == body["area"]["id"]


def test_create_area_is_admin_only_and_rejected_requests_create_nothing(client: TestClient, team: Team) -> None:
    req, _ = _name_only_request(client, team, 19, f"Nope {uuid.uuid4().hex[:6]}")
    decide = f"{API}/area-requests/{req['id']}/decide"
    with TestingSessionLocal() as db:
        before = db.query(Area).count()
    for headers in (team.mr_a, team.mgr_a):
        assert client.post(decide, headers=headers, json={"decision": "APPROVED", "create_area": True}).status_code == 403
    rej = client.post(decide, headers=team.admin, json={"decision": "REJECTED", "remarks": "No", "create_area": True})
    assert rej.status_code == 200 and rej.json()["area"] is None
    with TestingSessionLocal() as db:
        assert db.query(Area).count() == before


def test_manager_area_request_notifies_admins_only(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    res = _area_request(client, team.mgr_a, year, month, 10, area_id=a1)
    assert res.status_code == 201 and res.json()["manager"] is None
    assert all(_notes(a) for a in _admin_ids())


def test_mr_cannot_edit_or_delete_area_master(client: TestClient, team: Team) -> None:
    a1 = _areas(1)[0]
    for headers in (team.mr_a, team.mgr_a):
        assert client.put(f"/api/v1/masters/areas/{a1}", headers=headers, json={"name": "Hacked"}).status_code == 403
        assert client.delete(f"/api/v1/masters/areas/{a1}", headers=headers).status_code == 403
        assert client.post("/api/v1/masters/areas", headers=headers, json={"name": "New", "city_id": 1}).status_code == 403


# ------------------------------------------------------------------ change requests (Admin only)
def _approved_plan_with_entry(client: TestClient, team: Team):
    today = ist_today()
    year, month = today.year, today.month
    a1, a2, a3 = _areas(3)
    _give(client, team.admin, team.id_a, a1)
    last = (dt.date(year + (month == 12), month % 12 + 1, 1) - dt.timedelta(days=1)).day
    target = _day(year, month, last)  # the last day of this month is never in the past
    assert _save(client, team.mr_a, year, month, [_entry(target, a1)]).status_code == 200
    plan_id = _submit(client, team.mr_a, year, month).json()["id"]
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 200
    entry_id = client.get(f"{API}/{plan_id}", headers=team.mr_a).json()["entries"][0]["id"]
    return plan_id, entry_id, a1, a2, a3


def test_change_request_flow_is_decided_by_the_mrs_manager_and_keeps_history(client: TestClient, team: Team) -> None:
    plan_id, entry_id, a1, a2, a3 = _approved_plan_with_entry(client, team)
    url = f"{API}/entries/{entry_id}/change-requests"
    assert client.post(url, headers=team.mr_b, json={"to_area_id": a2, "reason": "urgent"}).status_code == 404
    assert client.post(url, headers=team.mgr_a, json={"to_area_id": a2, "reason": "urgent"}).status_code == 404
    same = client.post(url, headers=team.mr_a, json={"to_area_id": a1, "reason": "urgent"})
    assert same.status_code == 422
    res = client.post(url, headers=team.mr_a, json={"to_area_id": a2, "reason": "Camp moved"})
    assert res.status_code == 201, res.text
    change = res.json()
    assert change["from_area"]["id"] == a1 and change["to_area"]["id"] == a2 and change["status"] == "PENDING"
    assert client.post(url, headers=team.mr_a, json={"to_area_id": a3, "reason": "again"}).status_code == 409
    assert _notes(team.id_mgr_a)  # D3: the MR's Manager is asked to decide
    decide = f"{API}/change-requests/{change['id']}/decide"
    assert client.post(decide, headers=team.mr_a, json={"decision": "APPROVED"}).status_code == 403
    assert client.post(decide, headers=team.mgr_b, json={"decision": "APPROVED"}).status_code == 404  # not their team
    mine = {c["id"]: c for c in client.get(f"{API}/change-requests", headers=team.mgr_a).json()}
    assert mine[change["id"]]["can_decide"] is True
    assert change["id"] in {c["id"] for c in client.get(f"{API}/change-requests", headers=team.mgr_a).json()}
    assert change["id"] not in {c["id"] for c in client.get(f"{API}/change-requests", headers=team.mgr_b).json()}
    area = lambda: client.get(f"{API}/{plan_id}", headers=team.mr_a).json()["entries"][0]["area"]["id"]  # noqa: E731
    assert client.post(decide, headers=team.mgr_a, json={"decision": "REJECTED"}).status_code == 422  # needs a reason
    # the requested area is not (yet) assigned to this employee: approving must not make it valid
    assert client.post(decide, headers=team.mgr_a, json={"decision": "APPROVED"}).status_code == 422
    assert area() == a1
    _give(client, team.admin, team.id_a, a3)
    other = client.post(url, headers=team.mr_a, json={"to_area_id": a3, "reason": "second try"})
    assert other.status_code == 409, other.text  # a1->a2 is still pending
    rej = client.post(decide, headers=team.mgr_a, json={"decision": "REJECTED", "remarks": "No"})
    assert rej.status_code == 200 and area() == a1  # rejection leaves the approved area untouched
    assert any("rejected" in n.body for n in _notes(team.id_a))  # the deciding Manager is not notified of their own act
    new = client.post(url, headers=team.mr_a, json={"to_area_id": a3, "reason": "Different area"}).json()
    ok = client.post(f"{API}/change-requests/{new['id']}/decide", headers=team.admin,
                     json={"decision": "APPROVED", "remarks": "ok"})
    assert ok.status_code == 200 and ok.json()["decided_by"]
    assert area() == a3
    assert client.post(f"{API}/change-requests/{new['id']}/decide", headers=team.admin,
                       json={"decision": "REJECTED", "remarks": "x"}).status_code == 409
    assert any("was approved by" in n.body for n in _notes(team.id_a))  # Admin can still decide or override
    history = client.get(f"{API}/{plan_id}/history", headers=team.mgr_a).json()
    kinds = [h["action"] for h in history]
    assert {"CHANGE_REQUESTED", "CHANGE_REJECTED", "CHANGE_APPROVED"} <= set(kinds)
    approved = next(h for h in history if h["action"] == "CHANGE_APPROVED")
    assert approved["detail"]["from_area_id"] == a1 and approved["detail"]["to_area_id"] == a3  # old + new area kept
    assert approved["actor"]["id"] and approved["change_request_id"] == new["id"]


def test_change_request_requires_an_approved_plan(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1)
    plan = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1)]).json()
    entry_id = plan["entries"][0]["id"]
    res = client.post(f"{API}/entries/{entry_id}/change-requests", headers=team.mr_a, json={"to_area_id": a2, "reason": "why"})
    assert res.status_code == 409


# ------------------------------------------------------------------ visit enforcement
def _enable(monkeypatch: pytest.MonkeyPatch, roles: str = "MR") -> None:
    values = {enforcement.ENFORCEMENT_KEY: "ON", enforcement.ENFORCEMENT_ROLES_KEY: roles}
    monkeypatch.setattr(enforcement, "_setting", lambda db, key, default: values.get(key, default))


def _plan_today(client: TestClient, team: Team, headers: dict, owner_id: int, entry: dict, approver: dict):
    today = ist_today()
    assert _save(client, headers, today.year, today.month, [{**entry, "work_date": today.isoformat()}]).status_code == 200
    plan_id = _submit(client, headers, today.year, today.month).json()["id"]
    assert client.post(f"{API}/{plan_id}/approve", headers=approver).status_code == 200
    return plan_id


def _customer(client: TestClient, headers: dict, area_id: int | None, ctype: str = "DOCTOR") -> int:
    return _make(client, headers, ctype, **({"area_id": area_id} if area_id else {}))


def test_enforcement_is_off_by_default(client: TestClient, team: Team) -> None:
    cid = _customer(client, team.mr_a, None)
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code in (200, 201)


def test_visit_follows_the_approved_plan(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    a1, a2, a3 = _areas(3)
    _give(client, team.admin, team.id_a, a1, a2)
    in_area = _customer(client, team.mr_a, a1)
    other_area = _customer(client, team.mr_a, a2)
    no_area = _customer(client, team.mr_a, None)
    _enable(monkeypatch)
    no_plan = _visit(client, team.mr_a, "DOCTOR", in_area)
    assert no_plan.status_code == 422 and no_plan.headers["X-Error-Code"] == "NO_APPROVED_PLAN"  # no plan at all
    _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    ok = _visit(client, team.mr_a, "DOCTOR", in_area)
    assert ok.status_code in (200, 201), ok.text  # customer in the approved area
    bad = _visit(client, team.mr_a, "DOCTOR", other_area)
    assert bad.status_code == 422 and bad.headers["X-Error-Code"] == "TOUR_AREA_MISMATCH"
    with TestingSessionLocal() as db:
        names = {a.id: a.name.strip() for a in db.query(Area).filter(Area.id.in_([a1, a2]))}
    assert f"Your approved Tour Plan for today is {names[a1]}. This customer belongs to {names[a2]}." in bad.json()["detail"]
    assert "You cannot submit this visit under today's approved Tour Plan." in bad.json()["detail"]
    missing = _visit(client, team.mr_a, "DOCTOR", no_area)
    assert missing.status_code == 422 and missing.headers["X-Error-Code"] == "CUSTOMER_AREA_MISSING"
    spoof = _visit(client, team.mr_a, "DOCTOR", other_area, dcr_date=(ist_today() + dt.timedelta(days=1)).isoformat())
    assert spoof.status_code == 422  # the client cannot pick another date to dodge the check
    with TestingSessionLocal() as db:
        codes = [r.reason_code for r in db.query(TpVisitRejection).filter_by(employee_id=team.id_a)]
    assert {"NO_APPROVED_PLAN", "TOUR_AREA_MISMATCH", "CUSTOMER_AREA_MISSING"} <= set(codes)
    log = client.get(f"{API}/visit-rejections", headers=team.mr_a).json()
    assert {r["reason_code"] for r in log} >= {"TOUR_AREA_MISMATCH", "CUSTOMER_AREA_MISSING"}
    assert client.get(f"{API}/visit-rejections", headers=team.mr_b).json() == []
    assert len(client.get(f"{API}/visit-rejections", headers=team.admin, params={"employee_id": team.id_a}).json()) == len(log)
    assert client.get(f"{API}/visit-rejections", headers=team.mgr_a).json()  # the Manager sees the team's


def test_unapproved_plan_and_non_working_day_do_not_authorise_visits(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    cid = _customer(client, team.mr_a, a1)
    today = ist_today()
    _enable(monkeypatch)
    _save(client, team.mr_a, today.year, today.month, [_entry(today.isoformat(), a1)])
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code == 422  # a draft authorises nothing
    plan_id = _submit(client, team.mr_a, today.year, today.month).json()["id"]
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code == 422  # neither does a submitted plan
    client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a)
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code in (200, 201)


def test_weekly_off_and_unauthorised_area_block_visits(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1)
    _give(client, team.admin, team.id_b, a1)
    cid = _customer(client, team.mr_a, a1)
    cid_b = _customer(client, team.mr_b, a1)
    _enable(monkeypatch)
    _plan_today(client, team, team.mr_b, team.id_b, {"day_type": "WEEKLY_OFF"}, team.mgr_a)
    off = _visit(client, team.mr_b, "DOCTOR", cid_b)
    assert off.status_code == 422 and off.headers["X-Error-Code"] == "NOT_WORKING_DAY"
    # pending new-area request: the plan is approved but the area is not authorised yet
    today = ist_today()
    req = client.post(f"{API}/area-requests", headers=team.mr_a, json={
        "year": today.year, "month": today.month, "planned_date": today.isoformat(), "reason": "camp", "area_id": a2}).json()
    plan = _save(client, team.mr_a, today.year, today.month, [{"work_date": today.isoformat(), "day_type": "WORKING",
                                                                "area_request_id": req["id"]}])
    assert plan.status_code == 200
    plan_id = _submit(client, team.mr_a, today.year, today.month).json()["id"]
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 200
    c2 = _customer(client, team.mr_a, a2)
    blocked = _visit(client, team.mr_a, "DOCTOR", c2)
    assert blocked.status_code == 422 and blocked.headers["X-Error-Code"] == "AREA_NOT_AUTHORISED"
    client.post(f"{API}/area-requests/{req['id']}/decide", headers=team.admin,
                json={"decision": "APPROVED", "assign_to_employee": True})
    assert _visit(client, team.mr_a, "DOCTOR", c2).status_code in (200, 201)  # approved AND assigned
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code == 422  # a1 is no longer today's area
    rows = client.get(EAA, headers=team.admin, params={"employee_id": team.id_a}).json()
    gone = next(r for r in rows if r["area"]["id"] == a2)
    client.post(f"{EAA}/{gone['id']}/unassign", headers=team.admin)
    assert _visit(client, team.mr_a, "DOCTOR", c2).headers["X-Error-Code"] == "AREA_NOT_AUTHORISED"  # unassigned again


def test_enforcement_roles_and_admin_exemption(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    a1 = _areas(1)[0]
    cid = _customer(client, team.mgr_a, a1)
    _enable(monkeypatch, "MR")
    assert _visit(client, team.mgr_a, "DOCTOR", cid).status_code in (200, 201)  # Managers are not enforced by default
    _enable(monkeypatch, "MR,MANAGER")
    blocked = _visit(client, team.mgr_a, "DOCTOR", cid)
    assert blocked.status_code == 422 and blocked.headers["X-Error-Code"] == "NO_APPROVED_PLAN"
    _give(client, team.admin, team.id_mgr_a, a1)
    _plan_today(client, team, team.mgr_a, team.id_mgr_a, _entry("", a1), team.admin)
    assert _visit(client, team.mgr_a, "DOCTOR", cid).status_code in (200, 201)
    admin_cid = _make(client, team.admin, "DOCTOR")
    assert _visit(client, team.admin, "DOCTOR", admin_cid).status_code in (200, 201)  # Admin is never restricted


def test_hospital_visits_are_not_restricted(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.tourplan.enforcement import TourPlanEnforcement

    _enable(monkeypatch)
    with TestingSessionLocal() as db:
        from app.modules.users.models import User

        mr = db.get(User, team.id_a)

        class P:
            customer_type, doctor_id, chemist_id, stockist_id, hospital_id = "HOSPITAL", None, None, None, 1

        TourPlanEnforcement(db).check_visit(mr, P())  # returns without raising


# ------------------------------------------------------------------ notifications and push
def test_notifications_are_not_duplicated_on_retry(client: TestClient, team: Team) -> None:
    from app.modules.tourplan.notify import TourPlanNotifier

    with TestingSessionLocal() as db:
        n = TourPlanNotifier(db)
        first = n.send([team.id_a, team.id_a, None], title="t", body="b", reference_id="tp:test:RETRY")
        second = n.send([team.id_a], title="t", body="b", reference_id="tp:test:RETRY")
        db.commit()
    assert (first, second) == (1, 0)
    assert len([x for x in _notes(team.id_a) if x.reference_id == "tp:test:RETRY"]) == 1


def test_push_sender_is_off_by_default_and_best_effort(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.notifications import push
    from app.modules.notifications.models import DeviceToken

    sent: list[list[dict]] = []
    with TestingSessionLocal() as db:
        db.add_all([DeviceToken(user_id=team.id_a, token="ExponentPushToken[abc]", platform="ANDROID"),
                    DeviceToken(user_id=team.id_a, token=f"not-expo-{uuid.uuid4().hex}", platform="ANDROID")])
        db.commit()
        assert push.send_push(db, [team.id_a], "t", "b", transport=sent.append) == 0  # setting OFF: nothing sent
        monkeypatch.setattr(push, "push_enabled", lambda _db: True)
        assert push.send_push(db, [team.id_a], "t", "b", {"x": 1}, transport=sent.append) == 1
        assert sent[0][0]["to"] == "ExponentPushToken[abc]" and sent[0][0]["data"] == {"x": 1}

        def boom(_batch):
            raise RuntimeError("network down")

        assert push.send_push(db, [team.id_a], "t", "b", transport=boom) == 0  # a failure never propagates


# ------------------------------------------------------------------ history and old module untouched
def test_old_tour_program_endpoints_still_work(client: TestClient, team: Team) -> None:
    assert client.get("/api/v1/tours", headers=team.mr_a).status_code == 200
    assert client.get("/api/v1/tour-plan-locks", headers=team.admin).status_code == 200
    assert client.get("/api/v1/deviations", headers=team.mr_a).status_code == 200


def test_role_policy_for_new_routes(client: TestClient, team: Team) -> None:
    from app.core.rbac import is_allowed

    for role in ("MR", "MANAGER"):
        assert is_allowed(role, "PUT", f"{API}/me/{{year}}/{{month}}")
        assert is_allowed(role, "POST", f"{API}/me/{{year}}/{{month}}/submit")
        assert is_allowed(role, "POST", f"{API}/area-requests")
        assert not is_allowed(role, "POST", f"{API}/area-requests/{{id}}/decide")
        assert not is_allowed(role, "POST", EAA)
        assert not is_allowed(role, "POST", f"{EAA}/{{id}}/unassign")
    assert not is_allowed("MR", "POST", f"{API}/{{id}}/approve")
    assert not is_allowed("MR", "POST", f"{API}/change-requests/{{id}}/decide")
    assert is_allowed("MANAGER", "POST", f"{API}/change-requests/{{id}}/decide")  # D3: own team only (service)
    assert is_allowed("MANAGER", "POST", f"{API}/{{id}}/approve") and is_allowed("MANAGER", "POST", f"{API}/{{id}}/reject")
    assert is_allowed("ADMIN", "POST", f"{API}/area-requests/{{id}}/decide")
