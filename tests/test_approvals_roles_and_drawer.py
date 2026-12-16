"""Approvals by role (MR own, Manager team + own, Admin all) and the Manager drawer without Change Territory."""

# ruff: noqa: F811
from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_customer_isolation import Team, team  # noqa: F401
from tests.test_security_phase1 import _decide, _submit_leave_approval


def _ids(client: TestClient, headers: dict, path: str, **params) -> set[int]:
    res = client.get(f"/api/v1/approvals/{path}", headers=headers, params=params)
    assert res.status_code == 200, res.text
    return {r["id"] for r in res.json()}


def test_each_role_sees_only_the_requests_it_should(client: TestClient, team: Team) -> None:
    mr_a = _submit_leave_approval(client, team.mr_a)      # MR A (Manager A's team)
    mr_c = _submit_leave_approval(client, team.mr_c)      # MR C (Manager B's team)
    mgr_a = _submit_leave_approval(client, team.mgr_a)    # Manager A's own request (goes to Admin)

    # MR: only their own requests, in either list
    assert _ids(client, team.mr_a, "my-requests") == {mr_a}
    assert _ids(client, team.mr_a, "inbox") == {mr_a}
    # Manager A: the team's request in the inbox, never another team's, never their own to decide
    inbox = _ids(client, team.mgr_a, "inbox")
    assert mr_a in inbox and mr_c not in inbox and mgr_a not in inbox
    assert _ids(client, team.mgr_a, "my-requests") == {mgr_a}  # their own requests and their status
    # Manager B: only their team
    inbox_b = _ids(client, team.mgr_b, "inbox")
    assert mr_c in inbox_b and mr_a not in inbox_b and mgr_a not in inbox_b
    # Admin: everything
    assert {mr_a, mr_c, mgr_a} <= _ids(client, team.admin, "inbox")


def test_decisions_follow_the_hierarchy(client: TestClient, team: Team) -> None:
    mr_req = _submit_leave_approval(client, team.mr_a)
    mgr_req = _submit_leave_approval(client, team.mgr_a)
    assert _decide(client, team.mr_a, mr_req).status_code == 403          # an MR decides nothing
    assert _decide(client, team.mgr_b, mr_req).status_code == 404          # another team's Manager cannot even see it
    assert _decide(client, team.mgr_a, mgr_req).status_code in (403, 404)  # nobody approves their own request
    assert _decide(client, team.mgr_a, mr_req).status_code == 200          # the assigned Manager decides the MR's
    assert _decide(client, team.admin, mgr_req).status_code == 200         # Admin decides the Manager's
    # decided requests move to the right lists
    assert mgr_req in _ids(client, team.mgr_a, "my-requests")
    assert mr_req in _ids(client, team.mgr_a, "inbox", scope="HISTORY")


def test_manager_drawer_has_no_change_territory(client: TestClient, team: Team) -> None:
    def keys(headers: dict) -> set[str]:
        res = client.get("/api/v1/navigation/mobile-drawer", headers=headers)
        assert res.status_code == 200, res.text
        return {i["key"] for i in res.json()}

    manager = keys(team.mgr_a)
    assert "change_territory" not in manager and {"approvals", "my_team", "reports"} <= manager
    assert "approvals" in keys(team.admin)  # Admin's menu is untouched
