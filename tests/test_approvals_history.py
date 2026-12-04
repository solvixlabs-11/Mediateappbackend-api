"""Approvals inbox history scope: decided requests stay visible, within hierarchy rules."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_security_phase1 import (
    _create_user,
    _decide,
    _submit_leave_approval,
    _submit_tour,
)


def _ids(client: TestClient, headers: dict[str, str], scope: str | None = None) -> set[int]:
    params = {"scope": scope} if scope else {}
    res = client.get("/api/v1/approvals/inbox", headers=headers, params=params)
    assert res.status_code == 200, res.text
    return {r["id"] for r in res.json()}


def test_decided_request_moves_from_pending_to_history_for_manager(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str]
) -> None:
    app_id = _submit_tour(client, mr_headers)
    assert app_id in _ids(client, mgr_headers)
    assert app_id not in _ids(client, mgr_headers, "HISTORY")

    assert _decide(client, mgr_headers, app_id).status_code == 200

    assert app_id not in _ids(client, mgr_headers)  # default scope unchanged: pending only
    assert app_id in _ids(client, mgr_headers, "HISTORY")


def test_rejected_requests_also_appear_in_history(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str]
) -> None:
    app_id = _submit_leave_approval(client, mr_headers)
    assert _decide(client, mgr_headers, app_id, "REJECTED", "no receipt").status_code == 200
    res = client.get("/api/v1/approvals/inbox", headers=mgr_headers, params={"scope": "HISTORY"})
    row = next(r for r in res.json() if r["id"] == app_id)
    assert row["status"] == "REJECTED"


def test_admin_sees_all_decided_requests(
    client: TestClient,
    mr_headers: dict[str, str],
    mgr_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    app_id = _submit_tour(client, mr_headers)
    assert _decide(client, mgr_headers, app_id).status_code == 200
    assert app_id in _ids(client, admin_headers, "HISTORY")


def test_unrelated_manager_does_not_see_other_teams_history(
    client: TestClient,
    mr_headers: dict[str, str],
    mgr_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    _, _, other_mgr = _create_user(client, admin_headers, "MANAGER")
    app_id = _submit_tour(client, mr_headers)
    assert _decide(client, mgr_headers, app_id).status_code == 200
    assert app_id not in _ids(client, other_mgr, "HISTORY")


def test_mr_inbox_only_returns_own_requests_by_scope(
    client: TestClient,
    mr_headers: dict[str, str],
    mgr_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    _, _, other_mr = _create_user(client, admin_headers, "MR")
    pending_id = _submit_tour(client, mr_headers)
    decided_id = _submit_leave_approval(client, mr_headers)
    others_id = _submit_tour(client, other_mr)
    assert _decide(client, mgr_headers, decided_id).status_code == 200

    pending = _ids(client, mr_headers)
    history = _ids(client, mr_headers, "HISTORY")
    assert pending_id in pending and decided_id not in pending
    assert decided_id in history and pending_id not in history
    assert others_id not in pending | history


def test_invalid_scope_and_limit_are_rejected(
    client: TestClient, mgr_headers: dict[str, str]
) -> None:
    bad_scope = client.get("/api/v1/approvals/inbox", headers=mgr_headers, params={"scope": "ALL"})
    assert bad_scope.status_code == 422
    bad_limit = client.get("/api/v1/approvals/inbox", headers=mgr_headers, params={"limit": 0})
    assert bad_limit.status_code == 422


def test_limit_caps_history_size(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str]
) -> None:
    for _ in range(2):
        assert _decide(client, mgr_headers, _submit_leave_approval(client, mr_headers)).status_code == 200
    res = client.get(
        "/api/v1/approvals/inbox", headers=mgr_headers, params={"scope": "HISTORY", "limit": 1}
    )
    assert res.status_code == 200 and len(res.json()) == 1


def test_pending_count_unchanged_by_history(
    client: TestClient, mr_headers: dict[str, str], mgr_headers: dict[str, str]
) -> None:
    before = client.get("/api/v1/approvals/pending-count", headers=mgr_headers).json()["pending_count"]
    app_id = _submit_leave_approval(client, mr_headers)
    assert client.get("/api/v1/approvals/pending-count", headers=mgr_headers).json()["pending_count"] == before + 1
    assert _decide(client, mgr_headers, app_id).status_code == 200
    assert client.get("/api/v1/approvals/pending-count", headers=mgr_headers).json()["pending_count"] == before
