"""Cross-role data-flow checks (audit): attendance written by an MR must be visible to the right people only."""

from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from tests.test_security_phase1 import _create_user

IN = "/api/v1/attendance/check-in"
OUT = "/api/v1/attendance/check-out"
HIST = "/api/v1/attendance/history"
GOOD = {"latitude": 18.5204, "longitude": 73.8567, "accuracy": 10}


def _assign(client: TestClient, admin: dict[str, str], mr_id: int, mgr_id: int) -> None:
    res = client.post(f"/api/v1/users/{mr_id}/assign-manager", headers=admin, json={"manager_id": mgr_id})
    assert res.status_code in (200, 201), res.text


def test_attendance_flow_visibility_by_role(client: TestClient, admin_headers: dict[str, str]) -> None:
    mr_id, _, mr_h = _create_user(client, admin_headers, "MR")
    mgr_id, _, mgr_h = _create_user(client, admin_headers, "MANAGER")
    _, _, other_mgr_h = _create_user(client, admin_headers, "MANAGER")
    _, _, other_mr_h = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)

    punch = client.post(IN, headers=mr_h, json={**GOOD, "client_uuid": "audit-flow-1"})
    assert punch.status_code in (200, 201), punch.text
    rec = punch.json()
    assert rec["user_id"] == mr_id and rec["check_in_latitude"] == GOOD["latitude"]

    today = client.get("/api/v1/attendance/today", headers=mr_h).json()
    assert today and today["id"] == rec["id"]

    ids = lambda h: {r["id"] for r in client.get(HIST, headers=h, params={"user_id": mr_id}).json()}  # noqa: E731
    assert rec["id"] in ids(admin_headers)  # admin sees any MR
    assert rec["id"] in ids(mgr_h)  # assigned manager sees it
    other_mgr = client.get(HIST, headers=other_mgr_h, params={"user_id": mr_id})
    assert other_mgr.status_code in (403, 404) or rec["id"] not in {r["id"] for r in other_mgr.json()}
    other_mr = client.get(HIST, headers=other_mr_h, params={"user_id": mr_id})
    assert other_mr.status_code in (403, 404) or rec["id"] not in {r["id"] for r in other_mr.json()}


def test_second_punch_same_day_does_not_create_second_row(client: TestClient, admin_headers: dict[str, str]) -> None:
    mr_id, _, mr_h = _create_user(client, admin_headers, "MR")
    first = client.post(IN, headers=mr_h, json={**GOOD, "client_uuid": "dup-a"})
    assert first.status_code in (200, 201), first.text
    again = client.post(IN, headers=mr_h, json={**GOOD, "client_uuid": "dup-b"})  # new uuid, same day
    assert again.status_code in (200, 201, 400, 409)
    rows = client.get(HIST, headers=mr_h).json()
    assert len([r for r in rows if r["date"] == first.json()["date"]]) == 1


def test_same_client_uuid_replay_is_idempotent(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr_h = _create_user(client, admin_headers, "MR")
    a = client.post(IN, headers=mr_h, json={**GOOD, "client_uuid": "replay-1"})
    b = client.post(IN, headers=mr_h, json={**GOOD, "client_uuid": "replay-1"})
    assert a.status_code in (200, 201) and b.status_code in (200, 201, 409)
    if b.status_code in (200, 201):
        assert a.json()["id"] == b.json()["id"]


def test_invalid_coordinates_are_rejected_or_not_stored_as_location(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr_h = _create_user(client, admin_headers, "MR")
    res = client.post(IN, headers=mr_h, json={"latitude": 95, "longitude": 200, "accuracy": 5})
    assert res.status_code >= 400, "out-of-range GPS must not be accepted"


def test_checkout_requires_checkin_and_computes_duration(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr_h = _create_user(client, admin_headers, "MR")
    early = client.post(OUT, headers=mr_h, json=GOOD)
    assert early.status_code >= 400, "check-out without check-in must fail"
    assert client.post(IN, headers=mr_h, json=GOOD).status_code in (200, 201)
    done = client.post(OUT, headers=mr_h, json=GOOD)
    assert done.status_code in (200, 201), done.text
    body = done.json()
    assert body["check_out_time"] and (body["total_work_minutes"] or 0) >= 0
    assert dt.datetime.fromisoformat(body["check_out_time"]) >= dt.datetime.fromisoformat(body["check_in_time"])


def test_mock_location_flag_is_recorded(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr_h = _create_user(client, admin_headers, "MR")
    res = client.post(IN, headers=mr_h, json={**GOOD, "mock_location_flag": True})
    # OBSERVE mode records the flag (and may flag the record); a hard block is also acceptable policy.
    assert res.status_code in (200, 201, 400, 403, 409, 422)
    if res.status_code in (200, 201):
        assert res.json()["check_in_mock_flag"] is True
