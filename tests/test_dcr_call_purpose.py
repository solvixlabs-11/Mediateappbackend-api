"""DCR visits record why the call was made (GROUP / REGULAR / REMINDER) in a dedicated column."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.timezone import ist_today
from tests.test_rbac_policy import PUNE, _assign, _create_user
from tests.visit_helpers import punch_in

TODAY = ist_today().isoformat()


def _visit(client: TestClient, headers: dict[str, str], **extra):
    punch_in(client, headers, latitude=PUNE["latitude"], longitude=PUNE["longitude"])
    body = {
        "dcr_date": TODAY,
        "customer_type": "DOCTOR",
        "latitude": PUNE["latitude"],
        "longitude": PUNE["longitude"],
        "location_accuracy": PUNE["accuracy"],
        "client_uuid": uuid.uuid4().hex,
        **extra,
    }
    return client.post("/api/v1/dcr/visits", headers=headers, json=body)


def test_call_purpose_is_saved_and_returned(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    for purpose in ("GROUP", "REGULAR", "REMINDER"):
        res = _visit(client, mr, call_purpose=purpose, latitude=PUNE["latitude"] + (0.0001 if purpose == "REGULAR" else 0.0))
        assert res.status_code in (200, 201), res.text
        assert res.json()["call_purpose"] == purpose
        detail = client.get(f"/api/v1/dcr/visits/{res.json()['id']}", headers=mr)
        assert detail.json()["call_purpose"] == purpose


def test_purpose_is_optional_for_older_clients_and_validated(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    legacy = _visit(client, mr)
    assert legacy.status_code in (200, 201) and legacy.json()["call_purpose"] is None
    bad = _visit(client, mr, call_purpose="SOMETHING_ELSE")
    assert bad.status_code == 422


def test_visits_can_be_filtered_by_purpose_within_scope(client: TestClient, admin_headers: dict[str, str]) -> None:
    mgr_id, _, mgr = _create_user(client, admin_headers, "MANAGER")
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    other_id, _, other_mr = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)
    mine = _visit(client, mr, call_purpose="REMINDER").json()["id"]
    _visit(client, mr, call_purpose="GROUP")
    theirs = _visit(client, other_mr, call_purpose="REMINDER").json()["id"]

    ids = {v["id"] for v in client.get("/api/v1/dcr/visits", headers=mgr, params={"call_purpose": "REMINDER"}).json()}
    assert mine in ids and theirs not in ids  # filter works and team scoping still applies
    assert all(v["call_purpose"] == "REMINDER" for v in client.get(
        "/api/v1/dcr/visits", headers=admin_headers, params={"call_purpose": "REMINDER"}).json())
    assert client.get("/api/v1/dcr/visits", headers=mr, params={"call_purpose": "NOPE"}).status_code == 422
