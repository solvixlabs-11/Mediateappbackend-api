"""Admin control of the Monthly Tour Plan: on-behalf edit/submit, return, reopen, override approval, dashboard, history.

Rules under test
* Admin creates / edits / submits a plan for an MR or a Manager; every such action is recorded in the history.
* Admin may approve an MR plan (override); a Manager only their own team's; nobody their own.
* "Return for correction" and "reopen" need a reason; reopen is Admin only.
* A stale ``row_version`` is refused (409). The dashboard counts and the all-plans history are real and scoped.
"""

# ruff: noqa: F811
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_customer_isolation import Team, team  # noqa: F401
from tests.test_tour_plan_v2 import (
    API,
    _areas,
    _day,
    _entry,
    _give,
    _next_month,
    _notes,
    _save,
    _submit,
    _submitted_mr_plan,
)


def _admin_put(client: TestClient, headers: dict, emp: int, year: int, month: int, entries: list[dict], **extra):
    return client.put(f"{API}/admin/{emp}/{year}/{month}", headers=headers, json={"entries": entries, **extra})


# ------------------------------------------------------------------ on behalf
def test_admin_creates_edits_and_submits_for_an_mr(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1, a2 = _areas(3)[:2]
    _give(client, team.admin, team.id_a, a1, a2)
    shell = client.get(f"{API}/admin/{team.id_a}/{year}/{month}", headers=team.admin).json()
    assert shell["status"] == "NOT_CREATED" and shell["can_admin_edit"] is True
    made = _admin_put(client, team.admin, team.id_a, year, month, [_entry(_day(year, month, 1), a1)])
    assert made.status_code == 200, made.text
    plan = made.json()
    assert plan["status"] == "DRAFT" and plan["employee"]["id"] == team.id_a and plan["created_by"]["role"] == "ADMIN"
    edited = _admin_put(client, team.admin, team.id_a, year, month,
                        [_entry(_day(year, month, 1), a1), _entry(_day(year, month, 2), a2)], row_version=plan["row_version"])
    assert edited.status_code == 200 and len(edited.json()["entries"]) == 2
    hist = client.get(f"{API}/{plan['id']}/history", headers=team.admin).json()
    actions = [h["action"] for h in hist]
    assert actions[0] == "CREATED" and "ADMIN_EDITED" in actions
    last = [h for h in hist if h["action"] == "ADMIN_EDITED"][-1]
    assert last["actor"]["id"] == 1 or last["actor"]["role"] == "ADMIN"
    assert last["detail"]["on_behalf_of"] == team.id_a and last["detail"]["added"] == [_day(year, month, 2)]
    sub = client.post(f"{API}/admin/{team.id_a}/{year}/{month}/submit", headers=team.admin)
    assert sub.status_code == 200 and sub.json()["status"] == "SUBMITTED"
    assert sub.json()["reviewer"]["id"] == team.id_mgr_a  # still goes to the MR's own Manager


def test_admin_cannot_use_an_unassigned_area_on_behalf(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1, a2 = _areas(3)[:2]
    _give(client, team.admin, team.id_a, a1)
    res = _admin_put(client, team.admin, team.id_a, year, month, [_entry(_day(year, month, 1), a2)])
    assert res.status_code == 422 and "not assigned" in res.text  # the assignment gate is never bypassed


def test_admin_creates_a_plan_for_a_manager_and_decides_it(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_mgr_a, a1)
    made = _admin_put(client, team.admin, team.id_mgr_a, year, month, [_entry(_day(year, month, 3), a1)])
    assert made.status_code == 200 and made.json()["owner_role"] == "MANAGER"
    assert client.post(f"{API}/admin/{team.id_mgr_a}/{year}/{month}/submit", headers=team.admin).json()["status"] == "SUBMITTED"
    plan_id = made.json()["id"]
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 403  # no self-approval
    ok = client.post(f"{API}/{plan_id}/approve", headers=team.admin)
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"


def test_on_behalf_endpoints_are_admin_only(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    for headers in (team.mgr_a, team.mr_a):
        assert client.get(f"{API}/admin/{team.id_a}/{year}/{month}", headers=headers).status_code == 403
        assert _admin_put(client, headers, team.id_a, year, month, []).status_code == 403
        assert client.post(f"{API}/admin/{team.id_a}/{year}/{month}/submit", headers=headers).status_code == 403
    assert client.get(f"{API}/admin/999999/{year}/{month}", headers=team.admin).status_code == 404


def test_stale_row_version_is_refused(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    first = _admin_put(client, team.admin, team.id_a, year, month, [_entry(_day(year, month, 1), a1)]).json()
    # the MR edits meanwhile ...
    assert _save(client, team.mr_a, year, month, [_entry(_day(year, month, 2), a1)]).status_code == 200
    # ... so Admin's save based on the old version is refused instead of overwriting it silently
    stale = _admin_put(client, team.admin, team.id_a, year, month, [_entry(_day(year, month, 1), a1)],
                       row_version=first["row_version"])
    assert stale.status_code == 409


def test_admin_cannot_edit_an_approved_plan_until_it_is_reopened(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 200
    blocked = _admin_put(client, team.admin, team.id_a, year, month, [_entry(_day(year, month, 1), areas[0])])
    assert blocked.status_code == 409 and "Reopen" in blocked.text


# ------------------------------------------------------------------ decisions
def test_admin_override_approves_an_mr_plan(client: TestClient, team: Team) -> None:
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    listed = client.get(API, headers=team.admin).json()["items"]
    assert next(p for p in listed if p["id"] == plan_id)["can_decide"] is True
    done = client.post(f"{API}/{plan_id}/approve", headers=team.admin, json={"remarks": "override"})
    assert done.status_code == 200 and done.json()["status"] == "APPROVED"
    hist = client.get(f"{API}/{plan_id}/history", headers=team.admin).json()
    assert hist[-1]["action"] == "APPROVED" and hist[-1]["detail"]["admin_override"] is True


def test_return_for_correction_then_resubmit(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/return", headers=team.mgr_a, json={}).status_code == 422  # reason required
    assert client.post(f"{API}/{plan_id}/return", headers=team.mgr_a, json={"remarks": "x"}).status_code == 422
    assert client.post(f"{API}/{plan_id}/return", headers=team.mgr_b, json={"remarks": "not mine"}).status_code == 404
    assert client.post(f"{API}/{plan_id}/return", headers=team.mr_a, json={"remarks": "mine"}).status_code == 403
    back = client.post(f"{API}/{plan_id}/return", headers=team.mgr_a, json={"remarks": "add Dadar"})
    assert back.status_code == 200 and back.json()["status"] == "RETURNED"
    assert any("returned for correction" in n.body for n in _notes(team.id_a))
    me = client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()
    assert me["can_edit"] is True and me["decision_remarks"] == "add Dadar"  # editable, with the reason shown
    assert _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), areas[0])]).status_code == 200
    again = _submit(client, team.mr_a, year, month)
    assert again.status_code == 200 and again.json()["status"] == "SUBMITTED"
    statuses = [(h["from_status"], h["to_status"]) for h in client.get(f"{API}/{plan_id}/history", headers=team.admin).json()
                if h["action"] in ("RETURNED", "SUBMITTED")]
    assert ("SUBMITTED", "RETURNED") in statuses and ("RETURNED", "SUBMITTED") in statuses


def test_reopen_needs_admin_and_a_reason(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={"remarks": "why not"}).status_code == 409  # still SUBMITTED
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 200
    for headers in (team.mgr_a, team.mr_a):
        assert client.post(f"{API}/{plan_id}/reopen", headers=headers, json={"remarks": "please"}).status_code in (403, 404)
    assert client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={}).status_code == 422
    assert client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={"remarks": " "}).status_code == 422
    reopened = client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={"remarks": "wrong area on the 2nd"})
    assert reopened.status_code == 200 and reopened.json()["status"] == "DRAFT"
    assert client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()["can_edit"] is True
    last = client.get(f"{API}/{plan_id}/history", headers=team.admin).json()[-1]
    assert last["action"] == "REOPENED" and last["from_status"] == "APPROVED" and last["remarks"] == "wrong area on the 2nd"
    assert any("reopened" in n.body for n in _notes(team.id_a))


# ------------------------------------------------------------------ dashboard, list, history
def test_summary_counts_are_real_and_scoped(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    q = {"year": year, "month": month}
    before = client.get(f"{API}/summary", headers=team.admin, params=q).json()
    assert before["mr_plans"] >= 1 and before["submitted"] >= 1
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a).status_code == 200
    after = client.get(f"{API}/summary", headers=team.admin, params=q).json()
    assert after["approved"] == before["approved"] + 1 and after["submitted"] == before["submitted"] - 1
    mgr_b = client.get(f"{API}/summary", headers=team.mgr_b, params=q).json()
    assert mgr_b["mr_plans"] == 0  # another team's plans never count for this Manager
    mgr_a = client.get(f"{API}/summary", headers=team.mgr_a, params=q).json()
    assert mgr_a["mr_plans"] == 1


def test_list_has_day_counts_actor_fields_and_area_filter(client: TestClient, team: Team) -> None:
    year, month, plan_id, areas = _submitted_mr_plan(client, team)
    items = client.get(API, headers=team.admin, params={"year": year, "month": month, "area_id": areas[0]}).json()
    row = next(p for p in items["items"] if p["id"] == plan_id)
    assert row["working_days"] == 2 and row["admin_work_days"] == 0 and row["holidays"] == 0
    assert row["updated_at"] and row["created_by"]["id"] == team.id_a and row["can_return"] is True
    other = client.get(API, headers=team.admin, params={"year": year, "month": month, "area_id": 987654}).json()
    assert other["total"] == 0


def test_history_across_plans_is_scoped_and_read_only(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    allh = client.get(f"{API}/history", headers=team.admin, params={"year": year, "month": month}).json()
    assert allh["total"] >= 3 and {h["plan_id"] for h in allh["items"]} >= {plan_id}
    assert all(h["employee"] and h["actor"] for h in allh["items"])
    only = client.get(f"{API}/history", headers=team.admin, params={"action": "submitted"}).json()
    assert only["items"] and all(h["action"] == "SUBMITTED" for h in only["items"])
    assert client.get(f"{API}/history", headers=team.mgr_b, params={"year": year, "month": month}).json()["total"] == 0
    assert client.get(f"{API}/history", headers=team.mgr_a, params={"year": year, "month": month}).json()["total"] >= 3
    for verb in (client.put, client.delete, client.patch):  # history can never be changed through the API
        assert verb(f"{API}/history", headers=team.admin).status_code in (404, 405)
