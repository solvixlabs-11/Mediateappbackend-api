"""MR sign-in with Registration Code + registered mobile, and the Admin login-mapping tools."""

from __future__ import annotations

import itertools
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.common.validators import mobile_match_key, normalize_reg_code
from app.modules.users.models import User
from tests.auth_helpers import device_for

MR_LOGIN = "/api/v1/auth/login"
INVALID = "Invalid registration code or mobile number"
_mobiles = itertools.count(6300000001)  # test-only range


def _new_mobile() -> str:
    return str(next(_mobiles))


def _create_mr(client: TestClient, admin: dict[str, str], **extra) -> dict:
    body = {"full_name": f"MR Login {uuid.uuid4().hex[:6]}", "role_code": "MR", "phone": _new_mobile(), **extra}
    res = client.post("/api/v1/users", json=body, headers=admin)
    assert res.status_code in (200, 201), res.text
    data = res.json()
    data["_mobile"] = body["phone"]
    return data


def _mr_login(client: TestClient, code: str, mobile: str, **extra):
    """Sign in as the mobile app does: one stable device id per account unless a test passes its own."""
    extra.setdefault("device", device_for(code))
    return client.post(MR_LOGIN, json={"reg_code": code, "mobile": mobile, **extra})


def _bearer(res) -> dict[str, str]:
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


# ------------------------------------------------------------------ normalisation


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [("MED01", "MED01"), ("med1", "MED01"), (" Med-001 ", "MED01"), ("med118", "MED118"), ("MED10", "MED10")],
)
def test_reg_code_is_canonical_upper_case_med_sequence(raw: str, canonical: str) -> None:
    assert normalize_reg_code(raw) == canonical


@pytest.mark.parametrize("raw", ["MD01", "MED", "MED0", "EMP-0001", "01"])
def test_non_med_codes_are_rejected(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_reg_code(raw)


@pytest.mark.parametrize("raw", ["9198477396", "+919198477396", "09198477396", "91 9198477396"])
def test_mobile_match_key_accepts_stored_variants(raw: str) -> None:
    assert mobile_match_key(raw) == "9198477396"


# ------------------------------------------------------------------ sign-in


def test_valid_code_and_mobile_signs_in_as_mr(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    res = _mr_login(client, mr["reg_code"].lower(), "+91" + mr["_mobile"])
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["user"]["role"] == "MR" and body["user"]["reg_code"] == mr["reg_code"]
    assert body["access_token"] and body["refresh_token"]
    me = client.get("/api/v1/auth/me", headers=_bearer(res))
    assert me.status_code == 200 and me.json()["id"] == mr["id"]


def test_wrong_code_wrong_mobile_and_malformed_input_are_indistinguishable(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    wrong_mobile = _mr_login(client, mr["reg_code"], _new_mobile())
    unknown_code = _mr_login(client, "MED99999", mr["_mobile"])
    malformed = _mr_login(client, "XYZ123", "1234567890")
    for res in (wrong_mobile, unknown_code, malformed):
        assert res.status_code == 401
        assert res.json()["detail"] == INVALID
    # Too short to be a mobile at all: a format error, decided before any lookup
    assert _mr_login(client, mr["reg_code"], "12345").status_code == 422


def test_repeated_wrong_mobiles_lock_the_account(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    for _ in range(5):
        assert _mr_login(client, mr["reg_code"], _new_mobile()).status_code == 401
    assert _mr_login(client, mr["reg_code"], mr["_mobile"]).status_code == 429


def test_inactive_mr_cannot_sign_in(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    res = client.patch(f"/api/v1/users/{mr['id']}/status", json={"is_active": False}, headers=admin_headers)
    assert res.status_code == 200, res.text
    assert _mr_login(client, mr["reg_code"], mr["_mobile"]).status_code == 403


def test_admin_can_disable_sign_in_which_ends_sessions(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    login = _mr_login(client, mr["reg_code"], mr["_mobile"])
    assert login.status_code == 200
    res = client.put(f"/api/v1/users/{mr['id']}", json={"login_enabled": False}, headers=admin_headers)
    assert res.status_code == 200, res.text
    assert res.json()["profile"]["login_enabled"] is False
    assert client.get("/api/v1/auth/me", headers=_bearer(login)).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}).status_code == 401
    blocked = _mr_login(client, mr["reg_code"], mr["_mobile"])
    assert blocked.status_code == 403
    client.put(f"/api/v1/users/{mr['id']}", json={"login_enabled": True}, headers=admin_headers)
    assert _mr_login(client, mr["reg_code"], mr["_mobile"]).status_code == 200


def test_changing_the_login_mobile_ends_sessions_and_old_mobile_stops_working(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    login = _mr_login(client, mr["reg_code"], mr["_mobile"])
    new_mobile = _new_mobile()
    res = client.put(f"/api/v1/users/{mr['id']}", json={"phone": new_mobile}, headers=admin_headers)
    assert res.status_code == 200, res.text
    assert client.get("/api/v1/auth/me", headers=_bearer(login)).status_code == 401
    assert _mr_login(client, mr["reg_code"], mr["_mobile"]).status_code == 401
    assert _mr_login(client, mr["reg_code"], new_mobile).status_code == 200


def test_email_and_password_cannot_sign_in_anyone(client: TestClient) -> None:
    res = client.post("/api/v1/auth/login", json={"email": "mr@mediatehealthcare.com", "password": "Mr@123"})
    assert res.status_code == 422


def test_mr_must_sign_in_from_a_mobile_device(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    res = client.post(MR_LOGIN, json={"reg_code": mr["reg_code"], "mobile": mr["_mobile"]})
    assert res.status_code == 403


def test_manager_and_admin_sign_in_with_code_and_mobile_and_get_their_own_role(
    client: TestClient, admin_headers
) -> None:
    for role in ("MANAGER", "ADMIN"):
        mobile = _new_mobile()
        res = client.post(
            "/api/v1/users",
            json={"full_name": f"Coded {role.title()}", "role_code": role, "phone": mobile},
            headers=admin_headers,
        )
        assert res.status_code in (200, 201), res.text
        signed = client.post(MR_LOGIN, json={"reg_code": res.json()["reg_code"], "mobile": mobile})
        assert signed.status_code == 200, signed.text
        assert signed.json()["user"]["role"] == role


def test_shared_mobile_blocks_sign_in_until_reviewed(client: TestClient, admin_headers, db_session: Session) -> None:
    mr = _create_mr(client, admin_headers)
    other = _create_mr(client, admin_headers)
    # Simulate a legacy duplicate that predates the uniqueness checks
    db_session.query(User).filter(User.id == other["id"]).update({"phone": "+91" + mr["_mobile"]})
    db_session.commit()
    res = _mr_login(client, mr["reg_code"], mr["_mobile"])
    assert res.status_code == 403 and "review" in res.json()["detail"]
    issues = client.get("/api/v1/users/login-mappings/issues", headers=admin_headers).json()
    flagged = {i["user_id"] for i in issues if i["issue"] == "DUPLICATE_MOBILE"}
    assert {mr["id"], other["id"]} <= flagged


# ------------------------------------------------------------------ token lifecycle


def test_mr_refresh_rotates_and_reuse_revokes_the_session(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    login = _mr_login(client, mr["reg_code"], mr["_mobile"]).json()
    first = client.post("/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert first.status_code == 200
    rotated = first.json()["refresh_token"]
    assert rotated != login["refresh_token"]
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert reuse.status_code == 401
    # The whole family is gone, including the rotated token and the new access token's session
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": rotated}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 401


def test_mr_logout_revokes_the_session_and_login_works_again(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    login = _mr_login(client, mr["reg_code"], mr["_mobile"])
    out = client.post(
        "/api/v1/auth/logout", json={"refresh_token": login.json()["refresh_token"]}, headers=_bearer(login)
    )
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(login)).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": login.json()["refresh_token"]}).status_code == 401
    assert _mr_login(client, mr["reg_code"], mr["_mobile"]).status_code == 200


def test_mr_token_does_not_grant_admin_or_manager_operations(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    headers = _bearer(_mr_login(client, mr["reg_code"], mr["_mobile"]))
    assert client.get("/api/v1/users", headers=headers).status_code == 403
    assert client.get("/api/v1/users/next-reg-code", headers=headers).status_code == 403
    assert client.post("/api/v1/users", json={"full_name": "Nope", "role_code": "MR"}, headers=headers).status_code == 403


def test_credentials_never_appear_in_security_events_or_audit(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    wrong = _new_mobile()
    _mr_login(client, mr["reg_code"], wrong)
    _mr_login(client, mr["reg_code"], mr["_mobile"])
    events = client.get("/api/v1/security/events?page_size=100", headers=admin_headers).text
    assert wrong not in events and mr["_mobile"] not in events and mr["reg_code"] not in events


# ------------------------------------------------------------------ Admin mapping tools


def test_new_mr_gets_the_next_code_in_sequence(client: TestClient, admin_headers) -> None:
    nxt = client.get("/api/v1/users/next-reg-code", headers=admin_headers)
    assert nxt.status_code == 200
    expected = nxt.json()["reg_code"]
    assert expected.startswith("MED") and expected == expected.upper()
    mr = _create_mr(client, admin_headers)
    assert mr["reg_code"] == expected
    following = client.get("/api/v1/users/next-reg-code", headers=admin_headers).json()["reg_code"]
    assert int(following[3:]) == int(expected[3:]) + 1


def test_codes_are_stored_upper_case_and_unique(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers, reg_code="med7101")
    assert mr["reg_code"] == "MED7101"
    dup = client.post(
        "/api/v1/users",
        json={"full_name": "Dup Code", "role_code": "MR", "phone": _new_mobile(), "reg_code": "MED7101"},
        headers=admin_headers,
    )
    assert dup.status_code == 409
    bad = client.post(
        "/api/v1/users",
        json={"full_name": "Bad Code", "role_code": "MR", "phone": _new_mobile(), "reg_code": "ABC1"},
        headers=admin_headers,
    )
    assert bad.status_code == 422


def test_mr_mobile_must_be_unique_among_active_employees(client: TestClient, admin_headers) -> None:
    mr = _create_mr(client, admin_headers)
    dup = client.post(
        "/api/v1/users",
        json={"full_name": "Dup Mobile", "role_code": "MR", "phone": "+91" + mr["_mobile"]},
        headers=admin_headers,
    )
    assert dup.status_code == 409


def test_manager_cannot_use_admin_mapping_tools(client: TestClient, mgr_headers) -> None:
    assert client.get("/api/v1/users/login-mappings/issues", headers=mgr_headers).status_code == 403
    assert client.get("/api/v1/users/next-reg-code", headers=mgr_headers).status_code == 403


def test_seeded_mr_profile_has_a_unique_code(db_session: Session) -> None:
    codes = [c for (c,) in db_session.query(User.registration_code).filter(User.registration_code.isnot(None))]
    assert len(codes) == len(set(codes))
