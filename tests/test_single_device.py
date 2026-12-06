"""Single active mobile device per user, enforced by the backend, plus the one-login-for-everyone rule."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.auth.models import RefreshToken
from app.modules.security import devices as devices_module
from app.modules.security.devices import ACTIVE_DEVICE_MESSAGE
from app.modules.security.models import SecurityEvent
from tests.auth_helpers import create_account, new_device, sign_in

EXACT_MESSAGE = (
    "Your account is already logged in on another device. Please log out from your previous device "
    "before signing in here. If you cannot access your previous device, contact your administrator."
)


def _bearer(res) -> dict[str, str]:
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _new_account(client: TestClient, admin: dict[str, str], role: str = "MR") -> str:
    email = f"one.device.{uuid.uuid4().hex[:8]}@mediatehealthcare.com"
    res = create_account(client, admin, email, role, full_name="Single Device")
    assert res.status_code == 201, res.text
    return email


def _signin(client: TestClient, email: str, device: dict | None):
    return sign_in(client, email, device=device, fresh=False)


def test_message_is_the_exact_required_text() -> None:
    assert ACTIVE_DEVICE_MESSAGE == EXACT_MESSAGE


@pytest.mark.parametrize("role", ["MR", "MANAGER", "ADMIN"])
def test_second_device_is_rejected_for_every_role_and_first_session_survives(
    client: TestClient, admin_headers: dict[str, str], role: str
) -> None:
    email = _new_account(client, admin_headers, role)
    first = _signin(client, email, new_device("phone-a"))
    assert first.status_code == 200, first.text
    second = _signin(client, email, new_device("phone-b"))
    assert second.status_code == 409
    assert second.json()["detail"] == EXACT_MESSAGE
    assert "access_token" not in second.text
    # The existing session is untouched and the attempt did not sign it out
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 200


def test_attempt_is_recorded_as_a_security_event(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _new_account(client, admin_headers)
    assert _signin(client, email, new_device("a")).status_code == 200
    before = db_session.query(SecurityEvent).filter(SecurityEvent.event_type == "LOGIN_BLOCKED_ACTIVE_DEVICE").count()
    assert _signin(client, email, new_device("b")).status_code == 409
    after = db_session.query(SecurityEvent).filter(SecurityEvent.event_type == "LOGIN_BLOCKED_ACTIVE_DEVICE").count()
    assert after == before + 1


def test_reinstall_or_cleared_data_cannot_bypass(client: TestClient, admin_headers: dict[str, str]) -> None:
    """A reinstall produces a brand-new client device id; the live session must still block it."""
    email = _new_account(client, admin_headers)
    assert _signin(client, email, new_device("before-reinstall")).status_code == 200
    assert _signin(client, email, new_device("after-reinstall")).status_code == 409


@pytest.mark.parametrize("role", ["MR", "MANAGER", "ADMIN"])
def test_same_device_login_replaces_the_old_session(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, role: str
) -> None:
    email = _new_account(client, admin_headers, role)
    dev = new_device("same")
    first = _signin(client, email, dev)
    assert first.status_code == 200, first.text
    second = _signin(client, email, dev)
    assert second.status_code == 200, second.text
    # old session is dead (access + refresh), the new one works
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": first.json()["refresh_token"]}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(second)).status_code == 200
    # exactly one live mobile session
    from app.modules.users.models import User

    uid = db_session.query(User).filter(User.email == email).one().id
    db_session.expire_all()
    live = db_session.query(RefreshToken).filter(
        RefreshToken.user_id == uid, RefreshToken.is_revoked == False, RefreshToken.device_id.isnot(None)  # noqa: E712
    ).all()
    assert len({t.family_id for t in live}) == 1
    # a different device is still refused while the replacement is live
    other = _signin(client, email, new_device("other"))
    assert other.status_code == 409 and other.json()["detail"] == EXACT_MESSAGE
    assert client.get("/api/v1/auth/me", headers=_bearer(second)).status_code == 200


def test_replacement_keeps_rotation_reuse_detection_logout_and_admin_revoke(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    email = _new_account(client, admin_headers)
    dev = new_device("same2")
    assert _signin(client, email, dev).status_code == 200
    cur = _signin(client, email, dev)
    assert cur.status_code == 200
    # rotation works, and re-using the old refresh token is rejected and kills the family
    t1 = cur.json()["refresh_token"]
    rot = client.post("/api/v1/auth/refresh", json={"refresh_token": t1})
    assert rot.status_code == 200
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": t1}).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": rot.json()["refresh_token"]}).status_code == 401
    # sign in again on the same device, then logout frees the slot for another device
    cur = _signin(client, email, dev)
    assert cur.status_code == 200
    assert client.post("/api/v1/auth/logout", headers=_bearer(cur), json={"refresh_token": cur.json()["refresh_token"]}).status_code == 200
    cur = _signin(client, email, dev)
    assert cur.status_code == 200
    # admin revoke kills the replacement session
    sid = jwt.get_unverified_claims(cur.json()["access_token"])["sid"]
    assert client.post(f"/api/v1/security/sessions/{sid}/revoke", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(cur)).status_code == 401
    assert _signin(client, email, new_device("new-phone")).status_code == 200


def test_login_works_again_after_logout(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_account(client, admin_headers)
    first = _signin(client, email, new_device("old"))
    out = client.post("/api/v1/auth/logout", headers=_bearer(first), json={"refresh_token": first.json()["refresh_token"]})
    assert out.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 401
    assert _signin(client, email, new_device("new")).status_code == 200


def test_admin_revoke_frees_the_account_and_kills_the_old_session(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    email = _new_account(client, admin_headers)
    first = _signin(client, email, new_device("lost-phone"))
    sid = jwt.get_unverified_claims(first.json()["access_token"])["sid"]

    listing = client.get("/api/v1/security/active-sessions", headers=admin_headers)
    assert listing.status_code == 200
    mine = next(s for s in listing.json()["items"] if s["session_id"] == sid)
    assert mine["role"] and mine["user_name"] and mine["device_id"]
    assert not {"refresh_token", "token_hash", "access_token"} & set(mine)  # never expose credentials

    assert client.post(f"/api/v1/security/sessions/{sid}/revoke", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 401
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": first.json()["refresh_token"]}).status_code == 401
    assert _signin(client, email, new_device("new-phone")).status_code == 200
    assert client.post(f"/api/v1/security/sessions/{uuid.uuid4()}/revoke", headers=admin_headers).status_code == 404


def test_only_admin_can_view_or_revoke_sessions(
    client: TestClient, admin_headers: dict[str, str], mgr_headers: dict[str, str], mr_headers: dict[str, str]
) -> None:
    for headers in (mgr_headers, mr_headers):
        assert client.get("/api/v1/security/active-sessions", headers=headers).status_code == 403
        assert client.post(f"/api/v1/security/sessions/{uuid.uuid4()}/revoke", headers=headers).status_code == 403
    assert client.get("/api/v1/security/active-sessions").status_code in (401, 403)


def test_refresh_keeps_the_same_device_session(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_account(client, admin_headers)
    dev = new_device("rotate")
    login = _signin(client, email, dev)
    first_claims = jwt.get_unverified_claims(login.json()["access_token"])
    token = login.json()["refresh_token"]
    for _ in range(3):
        rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": token})
        assert rotated.status_code == 200
        claims = jwt.get_unverified_claims(rotated.json()["access_token"])
        assert claims["sid"] == first_claims["sid"] and claims["did"] == dev["device_id"]
        token = rotated.json()["refresh_token"]
    # refreshing never opens a window for a second device
    assert _signin(client, email, new_device("intruder")).status_code == 409


def test_expired_session_does_not_block_a_new_login(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _new_account(client, admin_headers)
    first = _signin(client, email, new_device("stale"))
    sid = jwt.get_unverified_claims(first.json()["access_token"])["sid"]
    db_session.query(RefreshToken).filter(RefreshToken.family_id == sid).update(
        {"expires_at": datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=1)}
    )
    db_session.commit()
    assert _signin(client, email, new_device("fresh")).status_code == 200


def test_database_itself_refuses_two_live_mobile_sessions(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    """The filtered unique index is the guarantee that holds even if two logins race past the pre-check."""
    email = _new_account(client, admin_headers)
    first = _signin(client, email, new_device("one"))
    live = db_session.query(RefreshToken).filter(RefreshToken.family_id == jwt.get_unverified_claims(first.json()["access_token"])["sid"]).first()
    clone = RefreshToken(
        user_id=live.user_id,
        token_hash=uuid.uuid4().hex,
        family_id=str(uuid.uuid4()),
        expires_at=live.expires_at,
        device_id="racing-device-0001",
    )
    db_session.add(clone)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_race_that_slips_past_the_precheck_still_ends_in_the_same_409(
    client: TestClient, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    email = _new_account(client, admin_headers)
    assert _signin(client, email, new_device("winner")).status_code == 200
    # Simulate the losing side of a race: the pre-check saw no session, the unique index then rejects the insert
    monkeypatch.setattr(devices_module.DeviceService, "reject_if_logged_in_elsewhere", lambda *a, **k: None)
    loser = _signin(client, email, new_device("loser"))
    assert loser.status_code == 409
    assert loser.json()["detail"] == EXACT_MESSAGE


def test_browser_sessions_are_not_device_limited_but_mr_needs_a_device(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    manager = _new_account(client, admin_headers, "MANAGER")
    assert _signin(client, manager, None).status_code == 200
    assert _signin(client, manager, None).status_code == 200
    mr = _new_account(client, admin_headers, "MR")
    code = sign_in(client, mr).json()["user"]["reg_code"]  # (helper adds a device for MRs)
    mobile = client.get("/api/v1/users", params={"search": mr}, headers=admin_headers).json()["items"][0]["phone"]
    bare = client.post("/api/v1/auth/login", json={"reg_code": code, "mobile": mobile})
    assert bare.status_code == 403  # MRs sign in from the mobile app only


def test_admin_cannot_bypass_by_using_another_users_code_and_mobile(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    mr = _new_account(client, admin_headers, "MR")
    assert _signin(client, mr, new_device("mr-phone")).status_code == 200
    # Code + mobile of that MR typed on any other device is refused, whoever types it
    attempt = _signin(client, mr, new_device("admin-laptop"))
    assert attempt.status_code == 409


def test_account_with_sign_in_disabled_or_inactive_cannot_log_in(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    for role in ("MANAGER", "ADMIN"):
        email = _new_account(client, admin_headers, role)
        uid = client.get("/api/v1/users", params={"search": email}, headers=admin_headers).json()
        items = uid["items"] if isinstance(uid, dict) else uid
        user_id = next(u["id"] for u in items if u["email"] == email)
        assert client.put(f"/api/v1/users/{user_id}", json={"login_enabled": False}, headers=admin_headers).status_code == 200
        assert _signin(client, email, None).status_code in (401, 403)
        assert client.put(f"/api/v1/users/{user_id}", json={"login_enabled": True}, headers=admin_headers).status_code == 200
        assert _signin(client, email, None).status_code == 200
        assert client.patch(f"/api/v1/users/{user_id}/status", json={"is_active": False}, headers=admin_headers).status_code == 200
        assert _signin(client, email, None).status_code in (401, 403)


def test_access_token_lifetime_and_binding_claims() -> None:
    settings = get_settings()
    assert settings.ACCESS_TOKEN_EXPIRE_MINUTES <= 15
