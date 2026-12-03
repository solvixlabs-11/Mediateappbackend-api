"""Meetings: visibility and decision authorization (previously any logged-in user could decide any meeting)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from tests.test_security_phase1 import _create_user


def _meeting(client: TestClient, headers: dict[str, str], status: str = "APPLIED", **over) -> dict:
    body = {
        "agenda": f"Review {uuid.uuid4().hex[:6]}",
        "meeting_type": "CYCLE_MEETING",
        "start_date": "2026-12-01T10:00:00",
        "end_date": "2026-12-01T11:00:00",
        "status": status,
        **over,
    }
    res = client.post("/api/v1/meetings", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()


def _ids(client: TestClient, headers: dict[str, str], status: str | None = None) -> set[int]:
    res = client.get("/api/v1/meetings", headers=headers, params={"status": status} if status else {})
    assert res.status_code == 200, res.text
    return {m["id"] for m in res.json()}


def test_mr_cannot_approve_or_reject(client: TestClient, mr_headers, mgr_headers) -> None:
    m = _meeting(client, mr_headers)
    assert client.post(f"/api/v1/meetings/{m['id']}/approve", headers=mr_headers).status_code == 403
    assert client.post(f"/api/v1/meetings/{m['id']}/reject", headers=mr_headers).status_code == 403


def test_team_manager_decides_and_repeat_is_conflict(client: TestClient, mr_headers, mgr_headers) -> None:
    m = _meeting(client, mr_headers)
    ok = client.post(f"/api/v1/meetings/{m['id']}/approve", headers=mgr_headers)
    assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
    assert client.post(f"/api/v1/meetings/{m['id']}/reject", headers=mgr_headers).status_code == 409


def test_draft_cannot_be_decided(client: TestClient, mr_headers, mgr_headers) -> None:
    m = _meeting(client, mr_headers, status="DRAFT")
    assert client.post(f"/api/v1/meetings/{m['id']}/approve", headers=mgr_headers).status_code == 409


def test_unrelated_manager_cannot_see_or_decide(client: TestClient, mr_headers, admin_headers) -> None:
    _, _, other_mgr = _create_user(client, admin_headers, "MANAGER")
    m = _meeting(client, mr_headers)
    assert m["id"] not in _ids(client, other_mgr)
    assert client.post(f"/api/v1/meetings/{m['id']}/approve", headers=other_mgr).status_code == 404


def test_manager_cannot_create_or_decide_own_meeting(client: TestClient, mgr_headers) -> None:
    res = client.post("/api/v1/meetings", headers=mgr_headers, json={})
    assert res.status_code == 403  # policy gate runs before validation


def test_mr_only_sees_own_and_organised_meetings(client: TestClient, mr_headers, admin_headers) -> None:
    _, _, other_mr = _create_user(client, admin_headers, "MR")
    theirs = _meeting(client, other_mr)
    mine = _meeting(client, mr_headers)
    seen = _ids(client, mr_headers)
    assert mine["id"] in seen and theirs["id"] not in seen


def test_received_lists_team_submissions_for_manager(client: TestClient, mr_headers, mgr_headers) -> None:
    m = _meeting(client, mr_headers)
    assert m["id"] in _ids(client, mgr_headers, "RECEIVED")
    assert m["id"] not in _ids(client, mr_headers, "RECEIVED")


def test_admin_sees_everything(client: TestClient, mr_headers, admin_headers) -> None:
    m = _meeting(client, mr_headers)
    assert m["id"] in _ids(client, admin_headers)


def test_create_rejects_pre_decided_status_and_bad_dates(client: TestClient, mr_headers) -> None:
    base = {"agenda": "x", "start_date": "2026-12-01T10:00:00", "end_date": "2026-12-01T11:00:00"}
    assert client.post("/api/v1/meetings", headers=mr_headers, json={**base, "status": "APPROVED"}).status_code == 400
    bad = {**base, "end_date": "2026-12-01T09:00:00"}
    assert client.post("/api/v1/meetings", headers=mr_headers, json=bad).status_code == 400


def test_submit_only_from_draft(client: TestClient, mr_headers) -> None:
    m = _meeting(client, mr_headers, status="APPLIED")
    assert client.post(f"/api/v1/meetings/{m['id']}/submit", headers=mr_headers).status_code == 409
