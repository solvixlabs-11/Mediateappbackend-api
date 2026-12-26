"""One active login in total per account: browsers count exactly like phones.

Also covered: the web idle limit, sign-in without a device identity, and sessions opened before every login had one.
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.security import create_access_token, hash_token
from app.db.base import Base
from app.modules.auth.models import RefreshToken
from app.modules.auth.schemas import LoginRequest
from app.modules.auth.service import DEVICE_REQUIRED_DETAIL, MOBILE_REQUIRED_DETAIL, AuthService
from app.modules.security.devices import ACTIVE_DEVICE_MESSAGE
from app.modules.users.models import EmployeeProfile, Role, User
from tests.auth_helpers import (
    create_account,
    login_credentials,
    new_browser,
    new_device,
    next_test_mobile,
    sign_in,
)

IDLE = timedelta(hours=12)
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/143.0"
APP_UA = "MEDIATE360/1.0.0 (Android 15)"


def _bearer(res) -> dict[str, str]:
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _account(client: TestClient, admin: dict[str, str], role: str = "MANAGER") -> str:
    email = f"one.login.{uuid.uuid4().hex[:8]}@mediatehealthcare.com"
    assert create_account(client, admin, email, role, full_name="One Login").status_code == 201
    return email


def _signin(client: TestClient, email: str, device: dict):
    return sign_in(client, email, device=device, fresh=False)


def _refresh(client: TestClient, token: str, device: dict | None = None, ua: str = BROWSER_UA):
    body = {"refresh_token": token} | ({"device": device} if device else {})
    return client.post("/api/v1/auth/refresh", json=body, headers={"User-Agent": ua})


def _sid(res) -> str:
    return jwt.get_unverified_claims(res.json()["access_token"])["sid"]


def _live(db: Session, sid: str) -> RefreshToken:
    db.expire_all()
    return db.query(RefreshToken).filter(RefreshToken.family_id == sid, RefreshToken.is_revoked.is_(False)).one()


def _expires_in(db: Session, sid: str) -> timedelta:
    return _live(db, sid).expires_at.replace(tzinfo=UTC) - datetime.now(UTC)


def _legacy(db: Session, email: str, *, ua: str = BROWSER_UA, last_used: timedelta = timedelta(0)) -> tuple[str, str, dict]:
    """A session as the previous version stored it: no device id, 30 days. Returns (refresh token, sid, headers)."""
    user = db.query(User).filter(User.email == email).one()
    raw, sid, now = uuid.uuid4().hex, str(uuid.uuid4()), datetime.now(UTC)
    db.add(RefreshToken(user_id=user.id, token_hash=hash_token(raw), family_id=sid, user_agent=ua,
                        expires_at=now + timedelta(days=30), last_used_at=now - last_used))
    db.commit()
    access, _ = create_access_token(user.id, user.role.code, session_id=sid)
    return raw, sid, {"Authorization": f"Bearer {access}"}


# ---------------------------------------------------------------------------------- the rule


@pytest.mark.parametrize("role", ["ADMIN", "MANAGER"])
@pytest.mark.parametrize(
    ("first", "second"),
    [(new_browser, new_browser), (new_device, new_browser), (new_browser, new_device), (new_device, new_device)],
    ids=["browser-browser", "phone-browser", "browser-phone", "phone-phone"],
)
def test_second_login_is_refused_and_the_first_keeps_working(
    client: TestClient, admin_headers: dict[str, str], role: str, first, second
) -> None:
    email = _account(client, admin_headers, role)
    a, b = first(), second()
    one = _signin(client, email, a)
    assert one.status_code == 200, one.text
    two = _signin(client, email, b)
    assert two.status_code == 409 and two.json()["detail"] == ACTIVE_DEVICE_MESSAGE
    assert "access_token" not in two.text
    # the first session is untouched: its access token works and it can still be renewed
    assert client.get("/api/v1/auth/me", headers=_bearer(one)).status_code == 200
    renewed = _refresh(client, one.json()["refresh_token"])
    assert renewed.status_code == 200
    assert _signin(client, email, b).status_code == 409
    # logout releases the account for the other device
    out = client.post("/api/v1/auth/logout", headers=_bearer(renewed), json={})
    assert out.status_code == 200
    assert _signin(client, email, b).status_code == 200
    assert _signin(client, email, a).status_code == 409


def test_admin_revocation_releases_a_browser_session(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _account(client, admin_headers)
    one = _signin(client, email, new_browser())
    listed = client.get("/api/v1/security/active-sessions", headers=admin_headers).json()["items"]
    mine = next(s for s in listed if s["session_id"] == _sid(one))
    assert mine["platform"] == "web" and mine["model"] == "Chrome on Windows"
    assert client.post(f"/api/v1/security/sessions/{_sid(one)}/revoke", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(one)).status_code == 401
    assert _refresh(client, one.json()["refresh_token"]).status_code == 401
    assert _signin(client, email, new_browser()).status_code == 200


def test_same_browser_can_always_sign_in_again(client: TestClient, admin_headers: dict[str, str]) -> None:
    """A tab closed without logging out must not lock the account."""
    email, browser = _account(client, admin_headers), new_browser()
    one = _signin(client, email, browser)
    two = _signin(client, email, browser)
    assert two.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(one)).status_code == 401
    assert len(client.get("/api/v1/auth/sessions", headers=_bearer(two)).json()) == 1


# ---------------------------------------------------------------------------------- device identity


@pytest.mark.parametrize("role", ["ADMIN", "MANAGER"])
def test_no_device_identity_means_no_session(client: TestClient, admin_headers: dict[str, str], role: str) -> None:
    code, mobile, _ = login_credentials(_account(client, admin_headers, role))
    res = client.post("/api/v1/auth/login", json={"reg_code": code, "mobile": mobile})
    assert res.status_code == 400 and res.json()["detail"] == DEVICE_REQUIRED_DETAIL


def test_mr_cannot_use_the_web_even_with_a_browser_identity(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _account(client, admin_headers, "MR")
    res = _signin(client, email, new_browser())
    assert res.status_code == 403 and res.json()["detail"] == MOBILE_REQUIRED_DETAIL
    assert _signin(client, email, new_device()).status_code == 200  # and the attempt does not hold the account


@pytest.mark.parametrize(
    "device",
    [{"device_id": f"web-{'a' * 32}", "platform": "android"}, {"device_id": f"web-{'a' * 32}"},
     {"device_id": "mr-0123456789abcdef", "platform": "web"}],
)
def test_device_id_and_platform_must_agree(client: TestClient, admin_headers: dict[str, str], device: dict) -> None:
    assert _signin(client, _account(client, admin_headers), device).status_code == 422


# ---------------------------------------------------------------------------------- idle limit


def test_web_session_slides_and_phone_session_keeps_its_lifetime(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    web = _signin(client, _account(client, admin_headers), new_browser())
    assert IDLE <= _expires_in(db_session, _sid(web)) <= IDLE + timedelta(minutes=16)
    # nearly run out, then used: the full period starts again
    _live(db_session, _sid(web)).expires_at = datetime.now(UTC) + timedelta(minutes=1)
    db_session.commit()
    assert _refresh(client, web.json()["refresh_token"]).status_code == 200
    assert _expires_in(db_session, _sid(web)) >= IDLE

    phone = _signin(client, _account(client, admin_headers), new_device())
    days = timedelta(days=get_settings().REFRESH_TOKEN_EXPIRE_DAYS)
    assert days - timedelta(minutes=1) <= _expires_in(db_session, _sid(phone)) <= days
    assert _refresh(client, phone.json()["refresh_token"], ua=APP_UA).status_code == 200
    assert days - timedelta(minutes=1) <= _expires_in(db_session, _sid(phone)) <= days


def test_idle_web_session_ends_and_releases_the_account(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _account(client, admin_headers)
    one = _signin(client, email, new_browser())
    _live(db_session, _sid(one)).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db_session.commit()
    assert _signin(client, email, new_browser()).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(one)).status_code == 401
    assert _refresh(client, one.json()["refresh_token"]).status_code == 401


# ---------------------------------------------------------------------------------- sessions from before device ids


def test_legacy_browser_session_gets_an_identity_without_being_signed_out(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email, browser = _account(client, admin_headers), new_browser()
    raw, sid, headers = _legacy(db_session, email)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    res = _refresh(client, raw, browser)
    assert res.status_code == 200 and _sid(res) == sid
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200  # same session, nothing interrupted
    assert _live(db_session, sid).device_id == browser["device_id"]
    assert _signin(client, email, new_device()).status_code == 409


def test_legacy_session_in_use_blocks_a_new_login_but_an_abandoned_one_does_not(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    used = _account(client, admin_headers)
    _, sid, headers = _legacy(db_session, used)
    assert _signin(client, used, new_browser()).status_code == 409
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    # an Admin can see it and release the account
    listed = client.get("/api/v1/security/active-sessions", headers=admin_headers).json()["items"]
    assert next(s for s in listed if s["session_id"] == sid)["device_id"] is None
    assert client.post(f"/api/v1/security/sessions/{sid}/revoke", headers=admin_headers).status_code == 200
    assert _signin(client, used, new_browser()).status_code == 200

    abandoned = _account(client, admin_headers)
    _, _, headers = _legacy(db_session, abandoned, last_used=timedelta(minutes=21))
    assert _signin(client, abandoned, new_browser()).status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200  # not revoked by the new login


def test_legacy_session_that_cannot_get_the_place_keeps_working_for_a_limited_time(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _account(client, admin_headers)
    raw, sid, _ = _legacy(db_session, email, last_used=timedelta(hours=1))
    assert _signin(client, email, new_browser()).status_code == 200
    res = _refresh(client, raw, new_browser())
    assert res.status_code == 200
    assert _live(db_session, sid).device_id is None
    first_limit = _live(db_session, sid).expires_at
    assert _expires_in(db_session, sid) <= IDLE + timedelta(minutes=16)
    assert _refresh(client, res.json()["refresh_token"], new_browser()).status_code == 200
    assert _live(db_session, sid).expires_at == first_limit  # later renewals do not extend it


def test_legacy_phone_session_keeps_its_lifetime_and_its_place(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _account(client, admin_headers)
    raw, sid, _ = _legacy(db_session, email, ua=APP_UA, last_used=timedelta(days=2))
    assert _signin(client, email, new_browser()).status_code == 409
    assert _refresh(client, raw, ua=APP_UA).status_code == 200
    assert _expires_in(db_session, sid) > timedelta(days=29)


# ---------------------------------------------------------------------------------- simultaneous logins


def test_simultaneous_logins_leave_exactly_one_session(tmp_path) -> None:
    """Real threads with their own connections, started together: one wins, everyone else gets the 409."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}", connect_args={"timeout": 30})
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, autoflush=False)
    rounds, contenders = 5, 6
    with make() as db:
        role = Role(code="MANAGER", name="Manager")
        db.add(role)
        db.flush()
        mobiles = []
        for n in range(rounds):
            user = User(email=f"race{n}@example.com", full_name="Race", phone=next_test_mobile(), role_id=role.id,
                        registration_code=f"MED9{n:03d}", hashed_password="x")
            user.employee_profile = EmployeeProfile(login_enabled=True)
            db.add(user)
            mobiles.append(user.phone)
        db.commit()

    for n in range(rounds):
        barrier, results = threading.Barrier(contenders), []

        def attempt(i: int, n: int = n, barrier=barrier, results=results) -> None:
            device = new_browser() if i % 2 else new_device()
            with make() as db:
                request = LoginRequest(reg_code=f"MED9{n:03d}", mobile=mobiles[n], device=device)
                barrier.wait()
                try:
                    AuthService(db).login(request)
                    results.append(200)
                except Exception as exc:
                    results.append(getattr(exc, "status_code", repr(exc)))

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(contenders)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == [200] + [409] * (contenders - 1)
        with make() as db:
            user = db.query(User).filter(User.registration_code == f"MED9{n:03d}").one()
            assert db.query(RefreshToken).filter_by(user_id=user.id, is_revoked=False).count() == 1
    engine.dispose()
