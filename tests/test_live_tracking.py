"""Live tracking: role scoping, real coordinates only, no fabricated positions."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_security_phase1 import _create_user

URL = "/api/v1/users/live-tracking"
OLD_FAKE_LAT = 23.0225  # base of the removed synthetic formula


def _punch(client: TestClient, headers: dict[str, str], lat: float = 18.5204, lng: float = 73.8567) -> None:
    res = client.post("/api/v1/attendance/check-in", headers=headers, json={"latitude": lat, "longitude": lng, "accuracy": 12})
    assert res.status_code in (200, 201, 409), res.text


def _my_id(client: TestClient, headers: dict[str, str]) -> int:
    return client.get("/api/v1/auth/me", headers=headers).json()["id"]


def test_mr_cannot_use_team_live_tracking(client: TestClient, mr_headers: dict[str, str]) -> None:
    assert client.get(URL, headers=mr_headers).status_code == 403


def test_requires_authentication(client: TestClient) -> None:
    assert client.get(URL).status_code in (401, 403)


def test_manager_sees_only_assigned_mrs(
    client: TestClient, mgr_headers: dict[str, str], mr_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    team_mr = _my_id(client, mr_headers)
    other_id, _, other_headers = _create_user(client, admin_headers, "MR")  # not assigned to this manager
    _punch(client, mr_headers)
    _punch(client, other_headers)

    rows = client.get(URL, headers=mgr_headers).json()
    ids = {r["id"] for r in rows}
    assert team_mr in ids
    assert other_id not in ids
    assert all(r["id"] != _my_id(client, mgr_headers) for r in rows)  # no manager rows


def test_admin_sees_all_active_mrs_but_no_non_mr(
    client: TestClient, admin_headers: dict[str, str], mr_headers: dict[str, str]
) -> None:
    other_id, _, _ = _create_user(client, admin_headers, "MR")
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    ids = {r["id"] for r in client.get(URL, headers=admin_headers).json()}
    assert _my_id(client, mr_headers) in ids and other_id in ids
    assert mgr_id not in ids


def test_no_punch_means_location_unavailable_not_fake_coordinates(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    new_id, _, _ = _create_user(client, admin_headers, "MR")  # never punched
    row = next(r for r in client.get(URL, headers=admin_headers).json() if r["id"] == new_id)
    assert row["coordinates"] is None
    assert row["location_status"] == "UNAVAILABLE"
    assert row["status"] == "NOT PUNCHED IN"
    assert row["last_updated"] == "Location unavailable" and row["last_updated_at"] is None
    assert row["route_history"] == []


def test_real_punch_returns_real_coordinates_and_utc_instant(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    new_id, _, headers = _create_user(client, admin_headers, "MR")
    _punch(client, headers, 19.0760, 72.8777)
    row = next(r for r in client.get(URL, headers=admin_headers).json() if r["id"] == new_id)
    assert row["location_status"] == "AVAILABLE" and row["source"] == "ATTENDANCE_IN"
    assert row["coordinates"] == {"latitude": 19.076, "longitude": 72.8777}
    assert row["status"] == "PUNCHED IN" and row["last_updated_at"]
    assert len(row["route_history"]) == 1
    assert abs(row["coordinates"]["latitude"] - OLD_FAKE_LAT) > 1  # not the old synthetic base


def test_manager_without_team_gets_empty_list(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, headers = _create_user(client, admin_headers, "MANAGER")
    assert client.get(URL, headers=headers).json() == []


def test_unassigned_mr_gps_not_exposed_through_any_manager_view(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    mgr_id, _, mgr_h = _create_user(client, admin_headers, "MANAGER")
    stranger_id, _, stranger_h = _create_user(client, admin_headers, "MR")
    _punch(client, stranger_h, 12.9716, 77.5946)
    assert stranger_id not in {r["id"] for r in client.get(URL, headers=mgr_h).json()}
    # after an active assignment the manager can see it
    res = client.post(f"/api/v1/users/{stranger_id}/assign-manager", headers=admin_headers, json={"manager_id": mgr_id})
    assert res.status_code in (200, 201), res.text
    assert stranger_id in {r["id"] for r in client.get(URL, headers=mgr_h).json()}


# ---- /dashboard/admin/live-activity (same location policy) ----
ACTIVITY = "/api/v1/dashboard/admin/live-activity"


def test_live_activity_mr_forbidden_and_manager_scoped(
    client: TestClient, admin_headers: dict[str, str], mr_headers: dict[str, str]
) -> None:
    assert client.get(ACTIVITY, headers=mr_headers).status_code == 403
    mgr_id, _, mgr_h = _create_user(client, admin_headers, "MANAGER")
    stranger_id, _, stranger_h = _create_user(client, admin_headers, "MR")
    _punch(client, stranger_h, 12.9716, 77.5946)
    items = client.get(ACTIVITY, headers=mgr_h).json()["mr_activities"]
    assert items == []  # manager without team sees nobody
    client.post(f"/api/v1/users/{stranger_id}/assign-manager", headers=admin_headers, json={"manager_id": mgr_id})
    items = client.get(ACTIVITY, headers=mgr_h).json()["mr_activities"]
    assert [i["user_id"] for i in items] == [stranger_id]


def test_live_activity_admin_lists_only_mrs_never_other_roles(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    data = client.get(ACTIVITY, headers=admin_headers).json()
    assert mgr_id not in {i["user_id"] for i in data["mr_activities"]}
    assert data["summary"]["total_mrs"] == len(data["mr_activities"])


def test_live_activity_no_punch_has_null_location(client: TestClient, admin_headers: dict[str, str]) -> None:
    new_id, _, _ = _create_user(client, admin_headers, "MR")
    row = next(i for i in client.get(ACTIVITY, headers=admin_headers).json()["mr_activities"] if i["user_id"] == new_id)
    assert row["latitude"] is None and row["longitude"] is None
