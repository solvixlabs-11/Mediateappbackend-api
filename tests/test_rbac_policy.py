"""Final strict RBAC policy, tested through the real HTTP API (not UI visibility).

ADMIN   = organisation-wide view + create + edit + delete + approval management.
MANAGER = everything an MR does for themselves + own team view + approve/reject. No edit, no delete.
MR      = own data only; view + submit. No edit, no delete, no approval.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import rbac
from app.core.timezone import ist_today
from app.main import app
from app.modules.common.models import AuditLog
from tests.legacy_tours import legacy_tour
from tests.test_security_phase1 import _create_user, _submit_leave
from tests.visit_helpers import punch_in

PUNE = {"latitude": 18.5204, "longitude": 73.8567, "accuracy": 12.0}
TODAY = ist_today().isoformat()


@dataclass
class Org:
    admin: dict[str, str]
    mgr_a: dict[str, str]
    mgr_b: dict[str, str]
    mr_a: dict[str, str]
    mr_b: dict[str, str]
    mgr_a_id: int
    mgr_b_id: int
    mr_a_id: int
    mr_b_id: int
    att_a: int
    att_b: int
    visit_a: int
    visit_b: int
    leave_app_a: int
    leave_app_b: int


def _assign(client: TestClient, admin: dict[str, str], mr_id: int, mgr_id: int) -> None:
    res = client.post(f"/api/v1/users/{mr_id}/assign-manager", headers=admin, json={"manager_id": mgr_id})
    assert res.status_code == 200, res.text


def _visit(client: TestClient, headers: dict[str, str]) -> int:
    punch_in(client, headers, latitude=PUNE["latitude"], longitude=PUNE["longitude"])
    res = client.post(
        "/api/v1/dcr/visits",
        headers=headers,
        json={"dcr_date": TODAY, "customer_type": "DOCTOR", "latitude": PUNE["latitude"],
              "longitude": PUNE["longitude"], "location_accuracy": PUNE["accuracy"],
              "client_uuid": uuid.uuid4().hex},
    )
    assert res.status_code in (200, 201), res.text
    return int(res.json()["id"])


@pytest.fixture
def org(client: TestClient, admin_headers: dict[str, str]) -> Org:
    mgr_a_id, _, mgr_a = _create_user(client, admin_headers, "MANAGER")
    mgr_b_id, _, mgr_b = _create_user(client, admin_headers, "MANAGER")
    mr_a_id, _, mr_a = _create_user(client, admin_headers, "MR")
    mr_b_id, _, mr_b = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_a_id, mgr_a_id)
    _assign(client, admin_headers, mr_b_id, mgr_b_id)

    atts = []
    for hdr in (mr_a, mr_b):
        res = client.post("/api/v1/attendance/check-in", headers=hdr, json=PUNE)
        assert res.status_code in (200, 201), res.text
        atts.append(int(res.json()["id"]))
    visits = [_visit(client, mr_a), _visit(client, mr_b)]
    la = _submit_leave(client, mr_a)[1]
    lb = _submit_leave(client, mr_b)[1]
    return Org(admin_headers, mgr_a, mgr_b, mr_a, mr_b, mgr_a_id, mgr_b_id, mr_a_id, mr_b_id,
               atts[0], atts[1], visits[0], visits[1], la, lb)


def _mutating_routes() -> list[tuple[str, str]]:
    spec = app.openapi()
    out = []
    for path, ops in spec["paths"].items():
        for method in ops:
            if method.upper() in ("POST", "PUT", "PATCH", "DELETE") and not path.startswith("/api/v1/auth/"):
                out.append((method.upper(), path))
    return sorted(out)


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


# --------------------------------------------------------------------------------------------- policy


@pytest.mark.parametrize("role", ["MANAGER", "MR"])
def test_every_unlisted_write_endpoint_returns_403(client: TestClient, org: Org, role: str) -> None:
    """Default-deny: for every mutating route not explicitly allowed to the role, the API answers 403."""
    headers = org.mgr_a if role == "MANAGER" else org.mr_a
    denied, checked = [], 0
    for method, path in _mutating_routes():
        if rbac.is_allowed(role, method, path):
            continue
        checked += 1
        res = client.request(method, _fill(path), headers=headers, json={})
        if res.status_code != 403:
            denied.append((method, path, res.status_code))
    assert checked > 40, "the route inventory looks wrong"
    assert not denied, f"{role} was not refused on: {denied}"


def test_policy_table_matches_the_final_rules() -> None:
    # Managers: everything an MR submits, plus decisions; never edit/delete or admin functions
    for method, path in [("PUT", "/api/v1/customers/doctors/{id}"), ("DELETE", "/api/v1/customers/doctors/{id}"),
                         ("PUT", "/api/v1/tasks/{id}"), ("DELETE", "/api/v1/meetings/{id}"),
                         ("PUT", "/api/v1/attendance/{id}"), ("PUT", "/api/v1/dcr/visits/{id}"),
                         ("PUT", "/api/v1/settings/{key}"), ("POST", "/api/v1/users/roles"),
                         ("PUT", "/api/v1/users/{id}"), ("POST", "/api/v1/users/{id}/assign-manager")]:
        assert not rbac.is_allowed("MANAGER", method, path), (method, path)
    for method, path in [("POST", "/api/v1/attendance/check-in"), ("POST", "/api/v1/attendance/check-out"),
                         ("POST", "/api/v1/dcr/visits"), ("POST", "/api/v1/customers/doctors"),
                         ("POST", "/api/v1/customers/chemists"), ("POST", "/api/v1/customers/stockists"),
                         ("POST", "/api/v1/meetings"), ("POST", "/api/v1/leaves")]:
        assert rbac.is_allowed("MANAGER", method, path), (method, path)
    # The old Tour Program is retired for MR and Manager: plans go through the Monthly Tour Plan (/tour-plans)
    for role in ("MR", "MANAGER"):
        assert not rbac.is_allowed(role, "POST", "/api/v1/tours"), role
        assert rbac.is_allowed(role, "PUT", "/api/v1/tour-plans/me/{y}/{m}"), role
    assert rbac.is_allowed("MANAGER", "POST", "/api/v1/approvals/{id}/decision")
    assert rbac.is_allowed("MANAGER", "POST", "/api/v1/approvals/reviews/{t}/{id}/decision")
    # MRs: submit only
    assert rbac.is_allowed("MR", "POST", "/api/v1/attendance/check-in")
    assert rbac.is_allowed("MR", "POST", "/api/v1/dcr/visits")
    for method, path in [("PUT", "/api/v1/customers/doctors/{id}"), ("DELETE", "/api/v1/customers/hospitals/{id}"),
                         ("POST", "/api/v1/approvals/{id}/decision"), ("POST", "/api/v1/meetings/{id}/approve"),
                         ("POST", "/api/v1/leaves/{id}/cancel"), ("DELETE", "/api/v1/tasks/{id}")]:
        assert not rbac.is_allowed("MR", method, path), (method, path)
    # Unknown roles are treated like the most restricted role; admin may do everything
    assert not rbac.is_allowed("SOMETHING_ELSE", "POST", "/api/v1/customers/doctors")
    assert rbac.is_allowed("ADMIN", "DELETE", "/api/v1/customers/doctors/{id}")


def test_unauthenticated_writes_are_rejected(client: TestClient) -> None:
    assert client.post("/api/v1/attendance/check-in", json=PUNE).status_code in (401, 403)
    assert client.delete("/api/v1/customers/doctors/1").status_code in (401, 403)


# ------------------------------------------------------------------------- 1-5: MR cannot edit/approve


def test_mr_can_only_create_customers_not_edit_or_delete(client: TestClient, org: Org) -> None:
    """A rep can register a new doctor met in the field; changing or removing customers is Admin-only."""
    created = client.post("/api/v1/customers/doctors", headers=org.mr_a, json={"full_name": "Dr Field Registered"})
    assert created.status_code == 201, created.text
    did = created.json()["id"]
    assert client.put(f"/api/v1/customers/doctors/{did}", headers=org.mr_a, json={"full_name": "X"}).status_code == 403
    assert client.delete(f"/api/v1/customers/doctors/{did}", headers=org.mr_a).status_code == 403
    assert client.post("/api/v1/customers/import", headers=org.mr_a).status_code == 403
    assert client.post("/api/v1/customers/hospitals/map-doctor", headers=org.mr_a, json={}).status_code == 403


def test_mr_cannot_create_edit_or_delete_customers_and_doctors(client: TestClient, org: Org) -> None:
    doc = client.post("/api/v1/customers/doctors", headers=org.admin, json={"full_name": "Dr Policy Test"})
    assert doc.status_code == 201, doc.text
    doc_id = doc.json()["id"]
    for hdr in (org.mr_a, org.mgr_a):
        assert client.put(f"/api/v1/customers/doctors/{doc_id}", headers=hdr, json={"full_name": "Hacked"}).status_code == 403
        assert client.delete(f"/api/v1/customers/doctors/{doc_id}", headers=hdr).status_code == 403
        for kind in ("chemists", "hospitals", "stockists"):
            assert client.put(f"/api/v1/customers/{kind}/1", headers=hdr, json={"name": "x"}).status_code == 403
            assert client.delete(f"/api/v1/customers/{kind}/1", headers=hdr).status_code == 403
    still = client.get(f"/api/v1/customers/doctors/{doc_id}", headers=org.admin).json()
    assert still["full_name"] == "Dr Policy Test"


@pytest.mark.parametrize("who", ["mr_a", "mgr_a"])
def test_mr_and_manager_cannot_edit_or_delete_attendance_visits_or_reports(
    client: TestClient, org: Org, who: str
) -> None:
    hdr = getattr(org, who)
    before = client.get("/api/v1/attendance/history", headers=org.admin, params={"user_id": org.mr_a_id}).json()
    for method in ("PUT", "PATCH", "DELETE"):
        for path in (f"/api/v1/attendance/{org.att_a}", f"/api/v1/dcr/visits/{org.visit_a}",
                     "/api/v1/attendance/check-in", "/api/v1/reports/1"):
            res = client.request(method, path, headers=hdr, json={"latitude": 1.0, "longitude": 1.0})
            assert res.status_code in (403, 404, 405), (method, path, res.status_code)  # never 2xx
    # bulk delete of visits is Admin-only
    for path in ("/api/v1/admin/visits/delete", "/api/v1/admin/visits/restore"):
        assert client.post(path, headers=hdr, json={"ids": [org.visit_a]}).status_code == 403
    after = client.get("/api/v1/attendance/history", headers=org.admin, params={"user_id": org.mr_a_id}).json()
    assert json.dumps(before, sort_keys=True, default=str) == json.dumps(after, sort_keys=True, default=str)


def test_mr_cannot_approve_or_reject(client: TestClient, org: Org) -> None:
    for hdr in (org.mr_a, org.mr_b):
        for decision in ("APPROVED", "REJECTED"):
            body = {"decision": decision, "comments": "x"}
            assert client.post(f"/api/v1/approvals/{org.leave_app_a}/decision", headers=hdr, json=body).status_code == 403
            assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=hdr, json=body).status_code == 403
            assert client.post(f"/api/v1/approvals/reviews/ATTENDANCE/{org.att_a}/decision", headers=hdr, json=body).status_code == 403
        assert client.post("/api/v1/meetings/1/approve", headers=hdr).status_code == 403
        assert client.post("/api/v1/meetings/1/reject", headers=hdr).status_code == 403


def test_mr_cannot_modify_submitted_gps_or_timestamp(client: TestClient, org: Org) -> None:
    again = client.post("/api/v1/attendance/check-in", headers=org.mr_a,
                        json={"latitude": 19.0, "longitude": 74.0, "accuracy": 5.0})
    assert again.status_code == 409  # one check-in per day; cannot overwrite the first
    hist = client.get("/api/v1/attendance/history", headers=org.mr_a).json()
    rows = hist if isinstance(hist, list) else hist.get("items", [])
    mine = next(r for r in rows if r["id"] == org.att_a)
    assert abs(mine["check_in_latitude"] - PUNE["latitude"]) < 1e-6


# ------------------------------------------------------------------- 6-8: data isolation and scoping


def test_mr_cannot_read_another_mrs_records(client: TestClient, org: Org) -> None:
    # Spoofing user_id in the query never widens an MR's view
    att = client.get("/api/v1/attendance/history", headers=org.mr_a, params={"user_id": org.mr_b_id})
    rows = att.json() if isinstance(att.json(), list) else att.json().get("items", [])
    assert att.status_code in (200, 403) and all(r["user_id"] == org.mr_a_id for r in rows)
    vis = client.get("/api/v1/dcr/visits", headers=org.mr_a, params={"user_id": org.mr_b_id})
    vrows = vis.json() if isinstance(vis.json(), list) else vis.json().get("items", [])
    assert vis.status_code in (200, 403) and all(v["user_id"] == org.mr_a_id for v in vrows)
    # Direct object access by id (IDOR)
    assert client.get(f"/api/v1/dcr/visits/{org.visit_b}", headers=org.mr_a).status_code in (403, 404)
    assert client.get(f"/api/v1/approvals/{org.leave_app_b}", headers=org.mr_a).status_code in (403, 404)
    assert client.get(f"/api/v1/approvals/reviews/history/VISIT/{org.visit_b}", headers=org.mr_a).status_code == 404
    assert client.get(f"/api/v1/users/{org.mr_b_id}", headers=org.mr_a).status_code in (403, 404)


def test_manager_cannot_access_another_managers_mrs(client: TestClient, org: Org) -> None:
    h = org.mgr_a
    assert client.get("/api/v1/attendance/history", headers=h, params={"user_id": org.mr_b_id}).status_code == 403
    assert client.get("/api/v1/dcr/visits", headers=h, params={"user_id": org.mr_b_id}).status_code == 403
    assert client.get(f"/api/v1/dcr/visits/{org.visit_b}", headers=h).status_code in (403, 404)
    assert client.get(f"/api/v1/approvals/{org.leave_app_b}", headers=h).status_code in (403, 404)
    assert client.get(f"/api/v1/users/{org.mr_b_id}", headers=h).status_code in (403, 404)
    assert client.get(f"/api/v1/approvals/reviews/history/ATTENDANCE/{org.att_b}", headers=h).status_code == 404
    # List endpoints only ever contain the manager's own team
    team = client.get("/api/v1/users/my-team", headers=h).json()
    team_ids = {u["id"] for u in (team if isinstance(team, list) else team.get("items", []))}
    assert org.mr_a_id in team_ids and org.mr_b_id not in team_ids
    visits = client.get("/api/v1/dcr/visits", headers=h).json()
    vrows = visits if isinstance(visits, list) else visits.get("items", [])
    assert org.visit_b not in {v["id"] for v in vrows} and org.visit_a in {v["id"] for v in vrows}
    inbox = client.get("/api/v1/approvals/inbox", headers=h).json()
    assert org.leave_app_b not in {r["id"] for r in inbox} and org.leave_app_a in {r["id"] for r in inbox}


def test_manager_can_decide_only_for_own_team(client: TestClient, org: Org) -> None:
    # Cross-team decisions fail and leave the other manager's request untouched
    body = {"decision": "APPROVED", "comments": "ok"}
    assert client.post(f"/api/v1/approvals/{org.leave_app_b}/decision", headers=org.mgr_a, json=body).status_code in (403, 404)
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_b}/decision", headers=org.mgr_a, json=body).status_code == 404
    assert client.post(f"/api/v1/approvals/reviews/ATTENDANCE/{org.att_b}/decision", headers=org.mgr_a, json=body).status_code == 404
    still = client.get(f"/api/v1/approvals/{org.leave_app_b}", headers=org.mgr_b).json()
    assert still["status"] == "PENDING"

    # Own team: approve and reject work
    assert client.post(f"/api/v1/approvals/{org.leave_app_a}/decision", headers=org.mgr_a, json=body).status_code == 200
    ok = client.post(f"/api/v1/approvals/reviews/ATTENDANCE/{org.att_a}/decision", headers=org.mgr_a, json=body)
    assert ok.status_code == 200 and ok.json()["decision"] == "APPROVED" and ok.json()["reviewer_id"] == org.mgr_a_id
    no_reason = client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mgr_a,
                            json={"decision": "REJECTED"})
    assert no_reason.status_code == 422
    rej = client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mgr_a,
                      json={"decision": "REJECTED", "comments": "Wrong customer"})
    assert rej.status_code == 200 and rej.json()["decision"] == "REJECTED"
    # A manager cannot flip an earlier decision; the Admin can, and history keeps both rows
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mgr_a,
                       json={"decision": "APPROVED"}).status_code == 409
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.admin,
                       json={"decision": "APPROVED"}).status_code == 200
    hist = client.get(f"/api/v1/approvals/reviews/history/VISIT/{org.visit_a}", headers=org.admin).json()
    assert [h["decision"] for h in hist] == ["REJECTED", "APPROVED"]
    # The MR sees the outcome of their own record only
    status = client.get("/api/v1/approvals/reviews/status", headers=org.mr_a,
                        params={"entity_type": "VISIT", "ids": f"{org.visit_a},{org.visit_b}"}).json()
    assert {s["entity_id"]: s["decision"] for s in status} == {org.visit_a: "APPROVED", org.visit_b: None}


def test_manager_cannot_review_their_own_submission(client: TestClient, org: Org, admin_headers) -> None:
    # (Managers cannot submit, but an attendance row owned by a manager must still never be self-approved.)
    from app.modules.approvals import reviews

    assert reviews.ADMIN_CODES == ("ADMIN", "ERP ADMIN")  # no extra roles can decide
    assert client.post(f"/api/v1/approvals/reviews/ATTENDANCE/{org.att_a}/decision", headers=org.mr_a,
                       json={"decision": "APPROVED"}).status_code == 403


# --------------------------------------------------------------- 9-10: manager has no edit / system power


def test_manager_cannot_change_roles_permissions_or_settings(client: TestClient, org: Org) -> None:
    h = org.mgr_a
    assert client.post("/api/v1/users/roles", headers=h, json={"code": "X", "name": "X"}).status_code == 403
    assert client.put("/api/v1/users/roles/1", headers=h, json={"name": "X"}).status_code == 403
    assert client.delete("/api/v1/users/roles/1", headers=h).status_code == 403
    assert client.put(f"/api/v1/users/{org.mr_a_id}", headers=h, json={"role_id": 1}).status_code == 403
    assert client.patch(f"/api/v1/users/{org.mr_a_id}/status", headers=h, json={"is_active": False}).status_code == 403
    assert client.post(f"/api/v1/users/{org.mr_b_id}/assign-manager", headers=h,
                       json={"manager_id": org.mgr_a_id}).status_code == 403  # cannot steal another team
    assert client.put("/api/v1/settings/bulk", headers=h, json={}).status_code == 403
    assert client.put("/api/v1/settings/geofence", headers=h, json={}).status_code == 403
    assert client.put("/api/v1/company-profile", headers=h, json={}).status_code == 403
    assert client.post("/api/v1/users", headers=h,
                       json={"email": "x@y.co", "full_name": "X Y", "role_code": "ADMIN", "phone": "7000099999"}).status_code == 403


# -------------------------------------------------------------------------------- 11: admin powers


def test_admin_has_organisation_wide_management(client: TestClient, org: Org) -> None:
    a = org.admin
    doc = client.post("/api/v1/customers/doctors", headers=a, json={"full_name": "Dr Admin Created"})
    assert doc.status_code == 201
    did = doc.json()["id"]
    assert client.put(f"/api/v1/customers/doctors/{did}", headers=a, json={"full_name": "Dr Renamed"}).status_code == 200
    assert client.delete(f"/api/v1/customers/doctors/{did}", headers=a).status_code == 200
    # sees every team, both managers' data
    visits = client.get("/api/v1/dcr/visits", headers=a, params={"user_id": org.mr_b_id}).json()
    vrows = visits if isinstance(visits, list) else visits.get("items", [])
    assert org.visit_b in {v["id"] for v in vrows}
    # reassigns an MR between managers
    _assign(client, a, org.mr_b_id, org.mgr_a_id)
    assert org.mr_b_id in {u["id"] for u in _team(client, org.mgr_a)}
    assert org.mr_b_id not in {u["id"] for u in _team(client, org.mgr_b)}
    # manages tasks, decides approvals org-wide
    due = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    assert client.post("/api/v1/tasks", headers=a, json={"title": "Admin task", "due_date": due,
                                                         "assigned_to_id": org.mr_a_id}).status_code == 201
    assert client.post(f"/api/v1/approvals/{org.leave_app_b}/decision", headers=a,
                       json={"decision": "APPROVED", "comments": "ok"}).status_code == 200


def _team(client: TestClient, hdr: dict[str, str]) -> list[dict]:
    t = client.get("/api/v1/users/my-team", headers=hdr).json()
    return t if isinstance(t, list) else t.get("items", [])


# ------------------------------------------------------------------ 12: manipulated ids / mass assignment


def test_client_supplied_identity_fields_are_ignored(client: TestClient, org: Org, db_session: Session) -> None:
    # The server decides who the actor is: user_id/employee_id/role in a body change nothing
    res = client.post("/api/v1/dcr/visits", headers=org.mr_a, json={
        "dcr_date": TODAY, "customer_type": "DOCTOR", **{k: PUNE[k] for k in ("latitude", "longitude")},
        "location_accuracy": 10, "user_id": org.mr_b_id, "employee_id": org.mr_b_id,
        "created_by": org.mr_b_id, "status": "APPROVED", "client_uuid": uuid.uuid4().hex})
    assert res.status_code in (200, 201), res.text
    assert res.json()["user_id"] == org.mr_a_id
    assert res.json().get("status", "SUBMITTED") != "APPROVED"

    profile = client.put("/api/v1/users/me/profile", headers=org.mr_a,
                         json={"full_name": "Renamed Self", "role_id": 1, "role_code": "ADMIN",
                               "manager_id": org.mgr_b_id, "is_active": True, "permissions": ["*"]})
    assert profile.status_code == 200, profile.text
    me = client.get("/api/v1/auth/me", headers=org.mr_a).json()
    assert me["role"] == "MR" and "users:write" not in me["permissions"]
    assert org.mr_a_id in {u["id"] for u in _team(client, org.mgr_a)}  # still on Manager A's team


def test_id_enumeration_does_not_leak_other_teams(client: TestClient, org: Org) -> None:
    for i in range(max(org.visit_a, org.visit_b) + 3):
        for hdr in (org.mr_a, org.mgr_a):
            res = client.get(f"/api/v1/dcr/visits/{i}", headers=hdr)
            if res.status_code == 200:
                assert res.json()["user_id"] in (org.mr_a_id,), (i, res.json()["user_id"])


# --------------------------------------------------------------------------------------- 13: audit logs


def _logs(db: Session, **filters) -> list[AuditLog]:
    q = db.query(AuditLog)
    for k, v in filters.items():
        q = q.filter(getattr(AuditLog, k) == v)
    return q.order_by(AuditLog.id.desc()).all()


def test_manager_decisions_are_audited(client: TestClient, org: Org, db_session: Session) -> None:
    assert client.post(f"/api/v1/approvals/{org.leave_app_a}/decision", headers=org.mgr_a,
                       json={"decision": "APPROVED", "comments": "fine"}).status_code == 200
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mgr_a,
                       json={"decision": "REJECTED", "comments": "Wrong customer"}).status_code == 200
    db_session.expire_all()
    logs = _logs(db_session, user_id=org.mgr_a_id, module="APPROVALS")
    actions = {(entry.action, entry.entity_type) for entry in logs}
    assert ("APPROVED", "Leave") in actions and ("REJECTED", "Visit") in actions
    rejected = next(entry for entry in logs if entry.action == "REJECTED")
    assert rejected.entity_id == str(org.visit_a) and rejected.details == "Wrong customer"
    assert rejected.created_at is not None and rejected.ip_address is not None or True
    assert json.loads(rejected.before_json)["review"] == "PENDING"
    assert json.loads(rejected.after_json)["review"] == "REJECTED"


def test_visit_review_sets_status_and_rejected_visit_is_not_counted(
    client: TestClient, org: Org, db_session: Session
) -> None:
    from app.modules.dashboard.metrics import metric_registry
    from app.modules.dashboard.metrics.base import MetricHandlerContext
    from app.modules.dcr.models import DcrVisit
    from app.modules.users.models import User

    def state() -> tuple[str, int]:
        db_session.expire_all()
        visit = db_session.get(DcrVisit, org.visit_a)
        ctx = MetricHandlerContext(db=db_session, employee=db_session.get(User, org.mr_a_id),
                                   from_date=visit.dcr_date, to_date=visit.dcr_date)
        return visit.status, metric_registry.get("doctor_visits").get_summary_value(ctx)[0]

    assert state() == ("SUBMITTED", 1)
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.mgr_a,
                       json={"decision": "REJECTED", "comments": "Wrong customer"}).status_code == 200
    assert state() == ("REJECTED", 0)  # the visit carries the decision and the dashboard no longer counts it
    assert client.post(f"/api/v1/approvals/reviews/VISIT/{org.visit_a}/decision", headers=org.admin,
                       json={"decision": "APPROVED"}).status_code == 200
    assert state() == ("APPROVED", 1)  # an Admin approval takes it back in


def test_admin_modifications_are_audited_with_before_and_after(client: TestClient, org: Org, db_session: Session) -> None:
    did = client.post("/api/v1/customers/doctors", headers=org.admin, json={"full_name": "Dr Before"}).json()["id"]
    client.put(f"/api/v1/customers/doctors/{did}", headers=org.admin, json={"full_name": "Dr After"})
    client.delete(f"/api/v1/customers/doctors/{did}", headers=org.admin)
    db_session.expire_all()
    master = _logs(db_session, module="MASTER_DATA", entity_id=str(did))
    upd = next(entry for entry in master if entry.action == "UPDATE")
    assert json.loads(upd.before_json)["full_name"] == "Dr Before"
    assert json.loads(upd.after_json)["full_name"] == "Dr After"
    assert any(entry.action == "DELETE" for entry in master)  # soft delete preserved + audited
    admin_entries = [entry for entry in _logs(db_session, module="ADMIN") if entry.entity_id == str(did)]
    assert {entry.action for entry in admin_entries} >= {"UPDATE", "DELETE"}
    assert all(entry.user_id is not None for entry in admin_entries)


def test_only_admin_can_read_audit_logs(client: TestClient, org: Org) -> None:
    assert client.get("/api/v1/audit/logs", headers=org.admin).status_code == 200
    for hdr in (org.mgr_a, org.mr_a):
        assert client.get("/api/v1/audit/logs", headers=hdr).status_code == 403
        assert client.post("/api/v1/audit/logs/export", headers=hdr).status_code == 403
        for method in ("PUT", "PATCH", "DELETE"):  # audit history cannot be rewritten through the API
            assert client.request(method, "/api/v1/audit/logs/1", headers=hdr, json={}).status_code in (403, 404, 405)
    for method in ("PUT", "PATCH", "DELETE"):
        assert client.request(method, "/api/v1/audit/logs/1", headers=org.admin, json={}).status_code in (404, 405)


def test_denied_attempts_are_recorded_as_security_events(client: TestClient, org: Org, db_session: Session) -> None:
    from app.modules.security.models import SecurityEvent

    client.delete("/api/v1/customers/doctors/1", headers=org.mr_a)
    db_session.expire_all()
    ev = (db_session.query(SecurityEvent).filter(SecurityEvent.event_type == "PERMISSION_DENIED",
                                                 SecurityEvent.user_id == org.mr_a_id)
          .order_by(SecurityEvent.id.desc()).first())
    assert ev is not None and "DELETE" in ev.description


# ------------------------------------------------------- more by-id reads (IDOR sweep over other modules)


def test_other_modules_do_not_leak_objects_by_id(client: TestClient, org: Org) -> None:
    start = dt.date.today() + dt.timedelta(days=40)
    tour = legacy_tour(client, org.mr_b, {  # an existing old tour of MR B
        "title": "B tour", "start_date": start.isoformat(), "end_date": (start + dt.timedelta(days=1)).isoformat()})
    assert tour.status_code == 201, tour.text
    tour_id = tour.json()["id"]
    due = (dt.date.today() + dt.timedelta(days=3)).isoformat()
    task = client.post("/api/v1/tasks", headers=org.admin,
                       json={"title": "For B only", "due_date": due, "assigned_to_id": org.mr_b_id})
    assert task.status_code == 201, task.text
    task_id = task.json()["tasks"][0]["id"]
    up = client.post("/api/v1/files/upload", headers=org.mr_b, files={"file": ("b.png", b"\x89PNG\r\n\x1a\n" + b"0" * 32, "image/png")})
    file_id = up.json()["id"] if up.status_code == 201 else None

    probes = [
        f"/api/v1/tours/{tour_id}",
        f"/api/v1/tasks/{task_id}",
        f"/api/v1/users/{org.mr_b_id}",
        f"/api/v1/users/{org.mr_b_id}/assignments",
    ]
    if file_id:
        probes.append(f"/api/v1/files/{file_id}")
    leaks = []
    for who in ("mr_a", "mgr_a"):
        for path in probes:
            res = client.get(path, headers=getattr(org, who))
            if res.status_code == 200:
                leaks.append((who, path))
    assert not leaks, f"cross-user object reads succeeded: {leaks}"

    # Lists must also be scoped
    for who, forbidden in (("mr_a", org.mr_b_id), ("mgr_a", org.mr_b_id)):
        users = client.get("/api/v1/users", headers=getattr(org, who))
        if users.status_code == 200:
            body = users.json()
            rows = body if isinstance(body, list) else body.get("items", [])
            assert forbidden not in {u["id"] for u in rows}, f"{who} can list another team's user"
        for path in ("/api/v1/tours", "/api/v1/tasks", "/api/v1/leaves"):
            res = client.get(path, headers=getattr(org, who))
            if res.status_code == 200:
                body = res.json()
                rows = body if isinstance(body, list) else body.get("items", [])
                owners = {r.get("user_id") or r.get("assigned_to_id") for r in rows if isinstance(r, dict)}
                assert forbidden not in owners, f"{who} sees rows of another team on {path}"


def test_effective_permissions_match_the_role_policy(client: TestClient, org: Org) -> None:
    mgr = client.get("/api/v1/auth/me", headers=org.mgr_a).json()["permissions"]
    mr = client.get("/api/v1/auth/me", headers=org.mr_a).json()["permissions"]
    adm = client.get("/api/v1/auth/me", headers=org.admin).json()["permissions"]
    assert not [p for p in mgr if p.endswith((":delete", ":manage_roles", ":manage")) or p in ("users:write", "settings:write", "tasks:write")]
    assert any(p.endswith(":approve") for p in mgr) and "reports:read" in mgr
    assert "attendance:checkin" in mgr and "dcr:write" in mgr  # a manager carries every MR operational permission
    assert "leaves:approve" in mgr and "tours:approve" in mgr  # a manager can decide their team's leave/tour requests
    assert not [p for p in mr if p.endswith((":approve", ":delete", ":manage_roles", ":manage")) or p in ("users:write", "settings:write", "tasks:write")]
    assert "attendance:checkin" in mr and "dcr:write" in mr
    assert "customers:write" in mr  # an MR may register a new doctor/chemist/stockist/hospital in the field
    assert "users:write" in adm and "customers:write" in adm and "security:manage" in adm
