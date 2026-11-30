"""Managers may only read visits/attendance for themselves and their active team."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_security_phase1 import _create_user


def test_manager_cannot_read_unrelated_employees_visits_or_attendance(
    client: TestClient, mgr_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    other_id, _, _ = _create_user(client, admin_headers, "MR")  # not in the manager's team
    for path in ("/api/v1/dcr/visits", "/api/v1/attendance/history"):
        res = client.get(path, headers=mgr_headers, params={"user_id": other_id})
        assert res.status_code == 403, (path, res.text)


def test_manager_can_read_team_member_and_unfiltered_list_is_team_only(
    client: TestClient, mgr_headers: dict[str, str], mr_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    team_mr = client.get("/api/v1/auth/me", headers=mr_headers).json()["id"]
    other_id, _, other_headers = _create_user(client, admin_headers, "MR")

    # Both MRs check in so attendance rows exist
    for h in (mr_headers, other_headers):
        client.post("/api/v1/attendance/check-in", headers=h, json={"latitude": 18.5, "longitude": 73.8})

    own = client.get("/api/v1/attendance/history", headers=mgr_headers, params={"user_id": team_mr})
    assert own.status_code == 200
    listed = {r["user_id"] for r in client.get("/api/v1/attendance/history", headers=mgr_headers).json()}
    assert other_id not in listed


def test_admin_can_read_anyone_and_mr_only_sees_self(
    client: TestClient, admin_headers: dict[str, str], mr_headers: dict[str, str]
) -> None:
    mr_id = client.get("/api/v1/auth/me", headers=mr_headers).json()["id"]
    assert client.get("/api/v1/dcr/visits", headers=admin_headers, params={"user_id": mr_id}).status_code == 200
    rows = client.get("/api/v1/dcr/visits", headers=mr_headers, params={"user_id": 999999}).json()
    assert all(r["user_id"] == mr_id for r in rows)
