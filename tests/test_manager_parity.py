"""Corrected role model, tested through the real HTTP API.

ADMIN   = everything, including edit and delete (the only role that may edit or delete).
MANAGER = every operational action an MR has, for themselves (punch in/out, visits, customers, meetings, leave ...)
          PLUS team view and team approvals. Never edit/delete. Never another Manager's team.
MR      = operational actions for themselves. No edit/delete, no approvals.
"""

from __future__ import annotations

import datetime as dt
import uuid

import pytest
from fastapi.testclient import TestClient

from tests.test_meetings_security import _ids, _meeting
from tests.test_rbac_policy import PUNE, TODAY, Org, _visit, org  # noqa: F401  (org is a fixture)
from tests.test_security_phase1 import _submit_leave

API = "/api/v1"


# ---------------------------------------------------------------------------- manager == MR for own work


def test_manager_can_punch_in_and_out(client: TestClient, org: Org) -> None:  # noqa: F811
    res = client.post(f"{API}/attendance/check-in", headers=org.mgr_a, json=PUNE)
    assert res.status_code in (200, 201), res.text
    assert client.post(f"{API}/attendance/check-in", headers=org.mgr_a, json=PUNE).status_code == 409  # once a day
    out = client.post(f"{API}/attendance/check-out", headers=org.mgr_a, json=PUNE)
    assert out.status_code in (200, 201), out.text
    mine = client.get(f"{API}/attendance/history", headers=org.mgr_a)
    assert mine.status_code == 200 and mine.json()


def test_manager_can_create_and_submit_visits(client: TestClient, org: Org) -> None:  # noqa: F811
    vid = _visit(client, org.mgr_a)
    got = client.get(f"{API}/dcr/visits/{vid}", headers=org.mgr_a)
    assert got.status_code == 200 and got.json()["id"] == vid
    # the server clock decides the time for a manager exactly as for an MR: a back-dated visit is refused
    old = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    res = client.post(f"{API}/dcr/visits", headers=org.mgr_a,
                      json={"dcr_date": old, "customer_type": "DOCTOR", "latitude": 18.5, "longitude": 73.8,
                            "client_uuid": uuid.uuid4().hex})
    assert res.status_code == 422, res.text


@pytest.mark.parametrize("kind,body", [
    ("doctors", {"full_name": "Dr Manager Field"}),
    ("chemists", {"name": "Manager Chemist"}),
    ("stockists", {"name": "Manager Stockist"}),
])
def test_manager_can_add_doctors_chemists_and_stockists(client: TestClient, org: Org, kind: str, body: dict) -> None:  # noqa: F811
    res = client.post(f"{API}/customers/{kind}", headers=org.mgr_a, json=body)
    assert res.status_code == 201, res.text


def test_manager_can_create_and_submit_meetings_and_leave(client: TestClient, org: Org) -> None:  # noqa: F811
    m = _meeting(client, org.mgr_a)
    assert m["id"] in _ids(client, org.mgr_a)
    assert _submit_leave(client, org.mgr_a)[1]


def test_manager_permissions_include_every_mr_submit_permission(client: TestClient, org: Org) -> None:  # noqa: F811
    from app.core.rbac import MR_SUBMIT_PERMISSIONS

    me = client.get(f"{API}/auth/me", headers=org.mgr_a).json()
    assert MR_SUBMIT_PERMISSIONS <= set(me["permissions"])


# ---------------------------------------------------------------------------- nobody but Admin edits/deletes


@pytest.mark.parametrize("who", ["mgr_a", "mr_a"])
def test_only_admin_edits_or_deletes(client: TestClient, org: Org, who: str) -> None:  # noqa: F811
    hdr = getattr(org, who)
    doc = client.post(f"{API}/customers/doctors", headers=hdr, json={"full_name": f"Dr Own {who}"})
    assert doc.status_code == 201, doc.text
    did = doc.json()["id"]
    own_meeting = _meeting(client, hdr)["id"]
    punched = client.post(f"{API}/attendance/check-in", headers=hdr, json=PUNE)  # org MRs already punched in (409)
    own_att = int(punched.json()["id"]) if punched.status_code in (200, 201) else org.att_a
    own_visit = _visit(client, hdr)
    # not their own records ...
    for method, path in [("PUT", f"/customers/doctors/{did}"), ("DELETE", f"/customers/doctors/{did}"),
                         ("PUT", f"/meetings/{own_meeting}"), ("DELETE", f"/meetings/{own_meeting}"),
                         ("PUT", f"/attendance/{own_att}"), ("DELETE", f"/attendance/{own_att}"),
                         ("PUT", f"/dcr/visits/{own_visit}"), ("PATCH", f"/dcr/visits/{own_visit}"),
                         ("DELETE", f"/dcr/visits/{own_visit}")]:
        res = client.request(method, f"{API}{path}", headers=hdr, json={"latitude": 1.0, "full_name": "x"})
        assert res.status_code in (403, 404, 405), (who, method, path, res.status_code)
    # ... nor the team's
    for method, path in [("PUT", f"/dcr/visits/{org.visit_a}"), ("DELETE", f"/dcr/visits/{org.visit_a}"),
                         ("PUT", f"/attendance/{org.att_a}"), ("DELETE", f"/attendance/{org.att_a}")]:
        assert client.request(method, f"{API}{path}", headers=hdr, json={}).status_code in (403, 404, 405)
    # the records are untouched, and the Admin (only) can still edit/delete
    assert client.get(f"{API}/customers/doctors/{did}", headers=org.admin).json()["full_name"] == f"Dr Own {who}"
    assert client.put(f"{API}/customers/doctors/{did}", headers=org.admin, json={"full_name": "Edited by Admin"}).status_code == 200
    assert client.delete(f"{API}/customers/doctors/{did}", headers=org.admin).status_code in (200, 204)


# ---------------------------------------------------------------------------- approvals


def test_mr_cannot_approve_or_reject_anything(client: TestClient, org: Org) -> None:  # noqa: F811
    body = {"decision": "APPROVED", "remarks": "x"}
    assert client.post(f"{API}/approvals/{org.leave_app_a}/decision", headers=org.mr_a, json=body).status_code == 403
    assert client.post(f"{API}/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mr_a, json=body).status_code == 403
    m = _meeting(client, org.mr_a)
    for verb in ("approve", "reject"):
        assert client.post(f"{API}/meetings/{m['id']}/{verb}", headers=org.mr_a).status_code == 403


def test_manager_approves_only_their_team_and_never_their_own_work(client: TestClient, org: Org) -> None:  # noqa: F811
    body = {"decision": "APPROVED", "remarks": "ok"}
    # another manager's team: refused / hidden
    assert client.post(f"{API}/approvals/{org.leave_app_b}/decision", headers=org.mgr_a, json=body).status_code in (403, 404)
    assert client.post(f"{API}/approvals/reviews/VISIT/{org.visit_b}/decision", headers=org.mgr_a, json=body).status_code == 404
    other_meeting = _meeting(client, org.mr_b)
    assert client.post(f"{API}/meetings/{other_meeting['id']}/approve", headers=org.mgr_a).status_code == 404
    # own team: allowed
    assert client.post(f"{API}/approvals/{org.leave_app_a}/decision", headers=org.mgr_a, json=body).status_code == 200
    # their own submission goes to the Admin: a manager cannot decide it
    own_leave = _submit_leave(client, org.mgr_a)[1]
    assert client.post(f"{API}/approvals/{own_leave}/decision", headers=org.mgr_a, json=body).status_code in (403, 404)
    assert client.post(f"{API}/approvals/{own_leave}/decision", headers=org.admin, json=body).status_code == 200


# ---------------------------------------------------------------------------- team isolation (ID / parameter tampering)


def test_manager_a_cannot_reach_manager_b_team_by_changing_ids(client: TestClient, org: Org) -> None:  # noqa: F811
    h = org.mgr_a
    # list endpoints with someone else's user id
    for path in ("/attendance/history", "/dcr/visits", "/dcr/plans"):
        res = client.get(f"{API}{path}", headers=h, params={"user_id": org.mr_b_id})
        assert res.status_code in (403, 404) or not _contains_user(res, org.mr_b_id), (path, res.status_code)
    # direct record ids
    assert client.get(f"{API}/dcr/visits/{org.visit_b}", headers=h).status_code in (403, 404)
    assert client.get(f"{API}/users/{org.mr_b_id}", headers=h).status_code in (403, 404)
    # own team is visible
    assert client.get(f"{API}/dcr/visits/{org.visit_a}", headers=h).status_code == 200
    assert client.get(f"{API}/attendance/history", headers=h, params={"user_id": org.mr_a_id}).status_code == 200
    # a manager cannot attach another manager's MR (or themselves to one) - admin-only
    assert client.post(f"{API}/users/{org.mr_b_id}/assign-manager", headers=h,
                       json={"manager_id": org.mgr_a_id}).status_code == 403


def _contains_user(res, user_id: int) -> bool:
    body = res.json()
    items = body if isinstance(body, list) else body.get("items", body.get("data", []))
    return any(isinstance(i, dict) and i.get("user_id") == user_id for i in items or [])


def test_user_summary_and_manager_list_are_team_scoped(client: TestClient, org: Org) -> None:  # noqa: F811
    """Web Employee Master: a Manager's counts and manager dropdown must not expose other teams."""
    mgr = client.get(f"{API}/users/summary", headers=org.mgr_a).json()
    adm = client.get(f"{API}/users/summary", headers=org.admin).json()
    assert 1 <= mgr["total_subscriptions"] < adm["total_subscriptions"]
    assert mgr["total_subscriptions"] == mgr["active_subscriptions"] + mgr["pending_subscriptions"]
    listing = client.get(f"{API}/users", headers=org.mgr_a, params={"page_size": 100}).json()
    ids = {u["id"] for u in (listing["items"] if isinstance(listing, dict) else listing)}
    assert org.mr_b_id not in ids and org.mgr_b_id not in ids and org.mr_a_id in ids
    managers = {m["id"] for m in client.get(f"{API}/users/managers", headers=org.mgr_a).json()}
    assert managers <= {org.mgr_a_id}
    assert org.mgr_b_id in {m["id"] for m in client.get(f"{API}/users/managers", headers=org.admin).json()}


def test_manager_cannot_open_other_teams_dashboard_metrics(client: TestClient, org: Org) -> None:  # noqa: F811
    res = client.get(f"{API}/dashboard/visits-summary/{org.mr_b_id}/metrics/visits", headers=org.mgr_a)
    assert res.status_code in (400, 403, 404, 422), res.status_code
    assert client.get(f"{API}/dashboard/visits-summary", headers=org.mr_a).status_code in (200, 403)
    assert client.get(f"{API}/dashboard/admin/live-activity", headers=org.mgr_a).status_code in (200, 403)
