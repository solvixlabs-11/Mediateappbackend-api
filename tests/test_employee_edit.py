"""Admin employee edit: the web form sends profile fields, email and reporting manager in one PUT."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from tests.test_security_phase1 import _create_user


def _form_payload(**over) -> dict:
    return {
        "full_name": "Edited Name",
        "phone": "9876543210",
        "role_code": "MR",
        "reg_code": "EMP-777",
        "dob": "1990-05-01",
        "doj": "2020-01-15",
        "delay_days": 2,
        "city": "Pune",
        "state": "Maharashtra",
        "pincode": "411001",
        "salary": 25000,
        "per_km_rate": 4.5,
        "pan_no": "ABCDE1234F",
        **over,
    }


def test_admin_edits_profile_and_it_persists(client: TestClient, admin_headers) -> None:
    uid, _, _ = _create_user(client, admin_headers, "MR")
    res = client.put(f"/api/v1/users/{uid}", headers=admin_headers, json=_form_payload())
    assert res.status_code == 200, res.text
    got = client.get(f"/api/v1/users/{uid}", headers=admin_headers).json()
    assert got["full_name"] == "Edited Name" and got["phone"] == "9876543210"
    assert got["profile"]["city"] == "Pune" and got["profile"]["salary"] == 25000


def test_admin_edit_updates_email_and_manager(client: TestClient, admin_headers) -> None:
    mid, _, _ = _create_user(client, admin_headers, "MANAGER")
    uid, _, _ = _create_user(client, admin_headers, "MR")
    new_email = f"edited_{uuid.uuid4().hex[:6]}@mediatehealthcare.com"
    res = client.put(
        f"/api/v1/users/{uid}", headers=admin_headers, json=_form_payload(email=new_email, manager_id=mid)
    )
    assert res.status_code == 200, res.text
    got = client.get(f"/api/v1/users/{uid}", headers=admin_headers).json()
    assert got["email"] == new_email
    assert (got.get("current_manager") or {}).get("id") == mid


def test_edit_rejects_duplicate_email_and_bad_manager(client: TestClient, admin_headers) -> None:
    _, other_email, _ = _create_user(client, admin_headers, "MR")
    uid, _, _ = _create_user(client, admin_headers, "MR")
    assert client.put(f"/api/v1/users/{uid}", headers=admin_headers, json={"email": other_email}).status_code == 409
    assert client.put(f"/api/v1/users/{uid}", headers=admin_headers, json={"manager_id": 999999}).status_code == 400


def test_manager_and_mr_cannot_edit_users(client: TestClient, admin_headers, mgr_headers, mr_headers) -> None:
    uid, _, _ = _create_user(client, admin_headers, "MR")
    for h in (mgr_headers, mr_headers):
        assert client.put(f"/api/v1/users/{uid}", headers=h, json={"full_name": "Hacked"}).status_code == 403
