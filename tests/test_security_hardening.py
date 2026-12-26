"""Security hardening tests: JWT/session binding, devices, GPS risk engine, monitoring API, HTTP hardening."""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy.orm import Session

from app.core import http_security
from app.core.config import get_settings
from app.core.security import create_access_token
from app.core.timezone import ist_today
from app.modules.notifications.models import Notification
from app.modules.security.events import SecurityEventService
from app.modules.security.models import GpsEvidence, SecurityEvent
from tests.auth_helpers import create_account, sign_in

settings = get_settings()
_counter = itertools.count(1)
PASSWORD = "Str0ngPass99"


def _device(n: str = "a") -> dict[str, str]:
    return {"device_id": f"test-device-{n}-{uuid.uuid4().hex[:8]}", "platform": "android", "model": "Pixel"}


def _new_mr(client: TestClient, admin_headers: dict[str, str], role: str = "MR") -> str:
    email = f"sec.user{next(_counter)}.{uuid.uuid4().hex[:6]}@mediatehealthcare.com"
    res = create_account(client, admin_headers, email, role, full_name="Security Tester")
    assert res.status_code == 201, res.text
    return email


def _login(client: TestClient, email: str, device: dict[str, str] | None = None):
    """Plain sign-in (strict: earlier sessions of the account are NOT cleared first)."""
    return sign_in(client, email, device=device, fresh=False)


def _bearer(res) -> dict[str, str]:
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
def mode(monkeypatch: pytest.MonkeyPatch):
    """Helper to flip a setting for one test (restored automatically)."""

    def _set(name: str, value) -> None:
        monkeypatch.setattr(settings, name, value)

    return _set


# ---------------------------------------------------------------------------------------------- JWT


def test_access_token_carries_hardened_claims(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers)
    dev = _device()
    res = _login(client, email, dev)
    assert res.status_code == 200
    claims = jwt.get_unverified_claims(res.json()["access_token"])
    assert claims["iss"] == settings.JWT_ISSUER
    assert claims["aud"] == settings.JWT_AUDIENCE
    assert claims["jti"] and claims["sid"] and claims["did"] == dev["device_id"]
    assert claims["exp"] - claims["iat"] <= 15 * 60 + 5


def test_token_with_wrong_issuer_or_secret_is_rejected(client: TestClient) -> None:
    now = int(datetime.now(UTC).timestamp())
    base = {"sub": "1", "type": "access", "iat": now, "nbf": now, "exp": now + 600}
    wrong_iss = jwt.encode(
        {**base, "iss": "evil", "aud": settings.JWT_AUDIENCE}, settings.SECRET_KEY, algorithm=settings.ALGORITHM
    )
    wrong_secret = jwt.encode(
        {**base, "iss": settings.JWT_ISSUER, "aud": settings.JWT_AUDIENCE}, "x" * 40, algorithm=settings.ALGORITHM
    )
    for token in (wrong_iss, wrong_secret, "not-a-jwt"):
        res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 401
        assert res.json()["detail"] == "Could not validate credentials"  # no internals leaked


def test_refresh_token_cannot_be_used_as_access_token(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers)
    refresh = _login(client, email).json()["refresh_token"]
    res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {refresh}"})
    assert res.status_code == 401


def test_logout_kills_the_access_token_immediately(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers)
    login = _login(client, email, _device())
    headers = _bearer(login)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    out = client.post("/api/v1/auth/logout", headers=headers, json={"refresh_token": login.json()["refresh_token"]})
    assert out.status_code == 200
    # The 15-minute access token is dead as soon as the session is revoked
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_refresh_reuse_revokes_the_whole_session(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers)
    login = _login(client, email, _device())
    old_refresh = login.json()["refresh_token"]
    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert rotated.status_code == 200
    # Replaying the already-used token is treated as theft
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert replay.status_code == 401
    # ...and the legitimately rotated token + access token are revoked too
    assert client.post("/api/v1/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]}).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(rotated)).status_code == 401


def _reuse_alerts(db: Session, user_id: int) -> tuple[int, int]:
    """(TOKEN_REUSE events, alerts sent to Admins) about this user."""
    events = db.query(SecurityEvent).filter(
        SecurityEvent.event_type == "TOKEN_REUSE", SecurityEvent.user_id == user_id
    ).count()
    told = db.query(Notification).filter(Notification.reference_id.like(f"sec:TOKEN_REUSE:{user_id}:%")).count()
    return events, told


@pytest.mark.parametrize("how", ["logout", "logout_all", "force_logout", "session_revoked", "same_device_login"])
def test_old_login_of_an_ended_session_is_refused_without_a_theft_alert(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, how: str
) -> None:
    """An app that restarts, or was signed out by an Admin, tries its saved login once more. That is not theft."""
    email, dev = _new_mr(client, admin_headers), _device()
    first = _login(client, email, dev).json()["refresh_token"]
    current = client.post("/api/v1/auth/refresh", json={"refresh_token": first})
    headers, refresh = _bearer(current), current.json()["refresh_token"]
    claims = jwt.get_unverified_claims(current.json()["access_token"])
    user_id = int(claims["sub"])
    ended = {
        "logout": lambda: client.post("/api/v1/auth/logout", headers=headers, json={"refresh_token": refresh}),
        "logout_all": lambda: client.post("/api/v1/auth/logout-all", headers=headers),
        "force_logout": lambda: client.post(f"/api/v1/users/{user_id}/force-logout", headers=admin_headers),
        "session_revoked": lambda: client.post(
            f"/api/v1/security/sessions/{claims['sid']}/revoke", headers=admin_headers
        ),
        "same_device_login": lambda: _login(client, email, dev),
    }[how]()
    assert ended.status_code == 200, ended.text

    for token in (refresh, first, refresh):  # the last one, an older one, and again
        res = client.post("/api/v1/auth/refresh", json={"refresh_token": token})
        assert res.status_code == 401 and "access_token" not in res.json()
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert _reuse_alerts(db_session, user_id) == (0, 0)
    # ...but it can still be found in the security log
    assert db_session.query(SecurityEvent).filter(
        SecurityEvent.user_id == user_id, SecurityEvent.event_type == "TOKEN_INVALID", SecurityEvent.risk_level == "LOW",
        SecurityEvent.description.like("%already ended%"),
    ).count() == 3
    if how == "same_device_login":  # the new session is not harmed by the old one
        assert client.get("/api/v1/auth/me", headers=_bearer(ended)).status_code == 200


def test_reuse_in_an_open_session_still_alerts_the_admins_once(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    email = _new_mr(client, admin_headers)
    login = _login(client, email, _device())
    old = login.json()["refresh_token"]
    user_id = int(jwt.get_unverified_claims(login.json()["access_token"])["sub"])
    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": old})
    for _ in range(3):
        assert client.post("/api/v1/auth/refresh", json={"refresh_token": old}).status_code == 401
    events, told = _reuse_alerts(db_session, user_id)
    assert events == 1 and told >= 1  # the first replay ended the session and raised the alert
    event = db_session.query(SecurityEvent).filter(
        SecurityEvent.event_type == "TOKEN_REUSE", SecurityEvent.user_id == user_id
    ).one()
    assert event.risk_level == "CRITICAL"
    assert client.get("/api/v1/auth/me", headers=_bearer(rotated)).status_code == 401


def test_refresh_keeps_session_and_device_binding(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers)
    dev = _device()
    login = _login(client, email, dev)
    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": login.json()["refresh_token"]})
    old = jwt.get_unverified_claims(login.json()["access_token"])
    new = jwt.get_unverified_claims(rotated.json()["access_token"])
    assert old["sid"] == new["sid"] and new["did"] == dev["device_id"]


def test_legacy_tokens_are_rejected_when_switched_off(client: TestClient, mode) -> None:
    now = int(datetime.now(UTC).timestamp())
    legacy = jwt.encode(
        {"sub": "1", "role": "ADMIN", "type": "access", "iat": now, "exp": now + 600},
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM,
    )
    mode("JWT_ACCEPT_LEGACY_TOKENS", False)
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy}"}).status_code == 401


# ------------------------------------------------------------------------------ sessions & devices


def test_user_can_list_and_revoke_own_sessions(client: TestClient, admin_headers: dict[str, str]) -> None:
    # Browser sessions carry no device and are not device-limited, so one manager can hold two of them
    email = _new_mr(client, admin_headers, role="MANAGER")
    first = _login(client, email)
    second = _login(client, email)
    sessions = client.get("/api/v1/auth/sessions", headers=_bearer(second)).json()
    assert len(sessions) == 2 and sum(s["current"] for s in sessions) == 1
    other = next(s for s in sessions if not s["current"])
    assert client.delete(f"/api/v1/auth/sessions/{other['session_id']}", headers=_bearer(second)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(first)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(second)).status_code == 200
    # Unknown / foreign session ids are indistinguishable
    assert client.delete(f"/api/v1/auth/sessions/{uuid.uuid4()}", headers=_bearer(second)).status_code == 404


def test_blocked_device_cannot_sign_in_and_admin_block_revokes_session(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    email = _new_mr(client, admin_headers)
    dev = _device()
    login = _login(client, email, dev)
    devices = client.get("/api/v1/security/devices", headers=admin_headers).json()["items"]
    mine = next(d for d in devices if d["device_id"] == dev["device_id"])
    blocked = client.post(
        f"/api/v1/security/devices/{mine['id']}/block", json={"reason": "Lost phone"}, headers=admin_headers
    )
    assert blocked.status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(login)).status_code == 401
    again = _login(client, email, dev)
    assert again.status_code == 403
    assert client.post(f"/api/v1/security/devices/{mine['id']}/unblock", headers=admin_headers).status_code == 200
    assert _login(client, email, dev).status_code == 200


def test_unknown_code_and_wrong_mobile_are_indistinguishable(client: TestClient, admin_headers: dict[str, str]) -> None:
    email = _new_mr(client, admin_headers, role="MANAGER")
    code = sign_in(client, email).json()["user"]["reg_code"]
    wrong_mobile = client.post("/api/v1/auth/login", json={"reg_code": code, "mobile": "7111111111"})
    unknown = client.post("/api/v1/auth/login", json={"reg_code": "MED98765", "mobile": "7111111111"})
    assert wrong_mobile.status_code == unknown.status_code == 401
    assert wrong_mobile.json()["detail"] == unknown.json()["detail"]


def test_no_password_credentials_are_exposed_or_accepted(client: TestClient, admin_headers: dict[str, str]) -> None:
    created = create_account(client, admin_headers, "nopw@mediatehealthcare.com", "MANAGER", password="Str0ngPass99")
    assert created.status_code == 201  # unknown input is ignored, never stored as a credential
    assert "password" not in created.text.lower().replace("force_password_change", "")
    # the account has no usable password: email+password sign-in is gone for everyone
    res = client.post("/api/v1/auth/login", json={"email": "nopw@mediatehealthcare.com", "password": "Str0ngPass99"})
    assert res.status_code == 422


# ------------------------------------------------------------------------------------------- GPS


PUNE = {"latitude": 18.5204, "longitude": 73.8567, "accuracy": 15.0}
DELHI = {"latitude": 28.6139, "longitude": 77.2090, "accuracy": 15.0}


def _mr_session(client: TestClient, admin_headers: dict[str, str]) -> tuple[dict[str, str], dict[str, str], str]:
    email = _new_mr(client, admin_headers)
    dev = _device()
    headers = _bearer(_login(client, email, dev))
    return headers, dev, email


def test_clean_check_in_is_allowed_and_leaves_evidence(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    headers, dev, _ = _mr_session(client, admin_headers)
    res = client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers)
    assert res.status_code in (200, 201), res.text
    row = db_session.query(GpsEvidence).filter(GpsEvidence.device_id == dev["device_id"]).one()
    assert row.decision == "ALLOW" and row.kind == "ATTENDANCE_IN" and row.reasons in (None, "")


def test_invalid_coordinates_are_always_rejected(client: TestClient, admin_headers: dict[str, str]) -> None:
    headers, _, _ = _mr_session(client, admin_headers)
    res = client.post(
        "/api/v1/attendance/check-in", json={"latitude": 0.0, "longitude": 0.0, "accuracy": 10}, headers=headers
    )
    assert res.status_code == 422
    assert res.headers.get("X-Error-Code") == "GPS_REJECTED"


def test_mock_location_is_flagged_in_observe_and_blocked_in_enforce(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("GPS_ENFORCEMENT_MODE", "OBSERVE")
    headers, dev, _ = _mr_session(client, admin_headers)
    ok = client.post("/api/v1/attendance/check-in", json={**PUNE, "mock_location_flag": True}, headers=headers)
    assert ok.status_code in (200, 201), ok.text  # observe: accepted but flagged
    flagged = db_session.query(GpsEvidence).filter(GpsEvidence.device_id == dev["device_id"]).one()
    assert flagged.decision == "FLAG" and "MOCK_LOCATION" in flagged.reasons
    assert (
        db_session.query(SecurityEvent)
        .filter(SecurityEvent.event_type == "MOCK_LOCATION", SecurityEvent.device_id == dev["device_id"])
        .count()
        >= 1
    )

    mode("GPS_ENFORCEMENT_MODE", "ENFORCE")
    headers2, _, _ = _mr_session(client, admin_headers)
    blocked = client.post("/api/v1/attendance/check-in", json={**PUNE, "mock_location_flag": True}, headers=headers2)
    assert blocked.status_code == 422 and blocked.headers.get("X-Error-Code") == "GPS_REJECTED"


def test_impossible_travel_is_rejected_when_enforcing(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("GPS_ENFORCEMENT_MODE", "ENFORCE")
    headers, dev, _ = _mr_session(client, admin_headers)
    assert client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers).status_code in (200, 201)
    res = client.post("/api/v1/attendance/check-out", json=DELHI, headers=headers)  # ~1,200 km a second later
    assert res.status_code == 422
    reasons = (
        db_session.query(GpsEvidence)
        .filter(GpsEvidence.device_id == dev["device_id"], GpsEvidence.decision == "BLOCK")
        .one()
        .reasons
    )
    assert "IMPOSSIBLE_SPEED" in reasons and "TELEPORT" in reasons


def test_stale_future_and_inaccurate_readings(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("GPS_ENFORCEMENT_MODE", "ENFORCE")
    now = datetime.now(UTC)
    cases = {
        "STALE_LOCATION": {**PUNE, "location_timestamp": (now - timedelta(seconds=300)).isoformat()},
        "FUTURE_TIMESTAMP": {**PUNE, "location_timestamp": (now + timedelta(minutes=10)).isoformat()},
        "LOW_ACCURACY": {**PUNE, "accuracy": 900.0},
    }
    for reason, body in cases.items():
        headers, dev, _ = _mr_session(client, admin_headers)
        res = client.post("/api/v1/attendance/check-in", json=body, headers=headers)
        assert res.status_code == 422, (reason, res.text)
        row = db_session.query(GpsEvidence).filter(GpsEvidence.device_id == dev["device_id"]).one()
        assert reason in row.reasons


def test_attendance_cannot_be_backdated_by_the_client(client: TestClient, admin_headers: dict[str, str]) -> None:
    headers, _, _ = _mr_session(client, admin_headers)
    old = (datetime.now(UTC) - timedelta(days=10)).date().isoformat()
    res = client.post("/api/v1/attendance/check-in", json={**PUNE, "date": old}, headers=headers)
    assert res.status_code == 422


# ---------------------------------------------------------------------------- device posture guard


def test_developer_options_block_attendance_and_visits(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    headers, dev, _ = _mr_session(client, admin_headers)
    report = client.post("/api/v1/security/device-status", json={"developer_options": True}, headers=headers)
    assert report.status_code == 200
    assert report.json()["submissions_allowed"] is False
    assert "DEVELOPER_OPTIONS_ENABLED" in report.json()["blocking_reasons"]

    blocked = client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers)
    assert blocked.status_code == 403
    assert blocked.headers.get("X-Error-Code") == "DEVICE_DEVELOPER_OPTIONS_ENABLED"
    visit = client.post(
        "/api/v1/dcr/visits",
        json={"dcr_date": ist_today().isoformat(), "customer_type": "DOCTOR", **PUNE,
              "location_accuracy": 10},
        headers=headers,
    )
    assert visit.status_code == 403
    assert (
        db_session.query(SecurityEvent)
        .filter(SecurityEvent.event_type == "SUBMISSION_BLOCKED_DEVICE", SecurityEvent.device_id == dev["device_id"])
        .count()
        >= 2
    )

    # Turning it off restores access
    assert client.post("/api/v1/security/device-status", json={"developer_options": False}, headers=headers).status_code == 200
    assert client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers).status_code in (200, 201)


def test_flag_policy_does_not_block(client: TestClient, admin_headers: dict[str, str], mode) -> None:
    mode("DEVELOPER_OPTIONS_POLICY", "FLAG")
    headers, _, _ = _mr_session(client, admin_headers)
    client.post("/api/v1/security/device-status", json={"developer_options": True}, headers=headers)
    assert client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers).status_code in (200, 201)


def test_stale_posture_report_is_ignored(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    from app.modules.security.models import DeviceRegistration

    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    headers, dev, _ = _mr_session(client, admin_headers)
    client.post("/api/v1/security/device-status", json={"developer_options": True}, headers=headers)
    row = db_session.query(DeviceRegistration).filter(DeviceRegistration.device_id == dev["device_id"]).one()
    row.security_reported_at = datetime.now(UTC) - timedelta(days=2)
    db_session.commit()
    assert client.post("/api/v1/attendance/check-in", json=PUNE, headers=headers).status_code in (200, 201)


# ------------------------------------------------------------------------ security monitoring API


def test_security_api_is_admin_only(client: TestClient, admin_headers: dict[str, str], mr_headers, mgr_headers) -> None:
    for path in ("summary", "events", "gps-evidence", "devices", "events/verify-chain"):
        assert client.get(f"/api/v1/security/{path}", headers=admin_headers).status_code == 200, path
        assert client.get(f"/api/v1/security/{path}", headers=mr_headers).status_code == 403, path
        assert client.get(f"/api/v1/security/{path}", headers=mgr_headers).status_code == 403, path
        assert client.get(f"/api/v1/security/{path}").status_code in (401, 403), path
    assert client.post("/api/v1/security/users/1/revoke-sessions", headers=mr_headers).status_code == 403


def test_security_events_are_filterable_and_never_contain_secrets(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    email = _new_mr(client, admin_headers)
    client.post("/api/v1/auth/login", json={"email": email, "password": "WrongPass99"})
    _login(client, email, _device())
    events = client.get("/api/v1/security/events?event_type=LOGIN_FAILED", headers=admin_headers).json()
    assert events["total"] >= 1 and all(e["event_type"] == "LOGIN_FAILED" for e in events["items"])
    blob = client.get("/api/v1/security/events?page_size=100", headers=admin_headers).text
    assert "WrongPass99" not in blob and PASSWORD not in blob and "hashed_password" not in blob
    summary = client.get("/api/v1/security/summary", headers=admin_headers).json()
    assert summary["total_events"] >= 1 and set(summary["by_risk"]) == {"LOW", "MEDIUM", "HIGH", "CRITICAL"}


def test_event_chain_verifies_and_detects_tampering(db_session: Session) -> None:
    for i in range(3):
        SecurityEventService.record(db_session, "LOGIN_SUCCESS", description=f"chain test {i}", commit=True)
    assert SecurityEventService.verify_chain(db_session)["valid"] is True
    victim = db_session.query(SecurityEvent).order_by(SecurityEvent.id.desc()).offset(1).first()
    victim.description = "edited after the fact"
    db_session.commit()
    result = SecurityEventService.verify_chain(db_session)
    assert result["valid"] is False and result["first_invalid_id"] == victim.id
    victim.description = f"chain test {victim.id}"  # restore so later tests see a clean chain
    db_session.rollback()


def test_event_metadata_is_scrubbed() -> None:
    from app.modules.security.events import scrub

    cleaned = scrub({"password": "x", "refresh_token": "y", "Authorization": "z", "path": "/ok", "nested": {"api_key": "k"}})
    assert cleaned["path"] == "/ok"
    assert cleaned["password"] != "x" and cleaned["refresh_token"] != "y" and cleaned["Authorization"] != "z"
    assert cleaned["nested"]["api_key"] != "k"


# ------------------------------------------------------------------------------ HTTP hardening


@pytest.fixture
def limiter_on(mode) -> Iterator[None]:
    mode("RATE_LIMIT_ENABLED", True)
    http_security.limiter.reset()
    yield
    http_security.limiter.reset()


def test_login_is_rate_limited_per_client(client: TestClient, mode, limiter_on) -> None:
    mode("RATE_LIMIT_LOGIN_PER_MINUTE", 3)
    statuses = [
        sign_in(client, "ghost@mediatehealthcare.com", "Whatever99").status_code
        for _ in range(5)
    ]
    assert statuses[:3] == [401, 401, 401] and statuses[3:] == [429, 429]
    blocked = sign_in(client, "ghost@mediatehealthcare.com", "Whatever99")
    assert blocked.headers.get("Retry-After")


def test_x_forwarded_for_is_ignored_from_untrusted_peers(client: TestClient, mode, limiter_on) -> None:
    mode("RATE_LIMIT_LOGIN_PER_MINUTE", 2)
    codes = [
        client.post(
            "/api/v1/auth/login",
            json={"email": "ghost@mediatehealthcare.com", "password": "Whatever99"},
            headers={"X-Forwarded-For": f"203.0.113.{i}"},  # rotating the header must not evade the limit
        ).status_code
        for i in range(4)
    ]
    assert codes[2:] == [429, 429]


def test_security_headers_present(client: TestClient) -> None:
    res = client.get("/health")
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert res.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
    auth = sign_in(client, "a@b.co", "Whatever99")
    assert auth.headers["cache-control"] == "no-store"


def test_oversized_json_body_is_rejected(client: TestClient, mode) -> None:
    mode("MAX_REQUEST_BODY_BYTES", 2000)
    res = client.post(
        "/api/v1/auth/login",
        content=b'{"email":"a@b.co","password":"' + b"x" * 5000 + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert res.status_code == 413


def test_unsafe_request_id_is_replaced(client: TestClient) -> None:
    res = client.get("/health", headers={"X-Request-ID": "bad id\r\nX-Injected: 1"})
    assert res.headers["x-request-id"] != "bad id"
    assert "x-injected" not in res.headers
    good = client.get("/health", headers={"X-Request-ID": "trace-12345678"})
    assert good.headers["x-request-id"] == "trace-12345678"


def test_cors_does_not_reflect_arbitrary_origin_with_credentials(client: TestClient, mode) -> None:
    mode("ALLOWED_ORIGINS", ["https://admin.example.com"])
    # CORS middleware was configured at import, so assert on the effective response instead of settings
    res = client.options(
        "/api/v1/auth/login",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert res.headers.get("access-control-allow-credentials") != "true" or (
        res.headers.get("access-control-allow-origin") != "https://evil.example"
    )


_PROD_OK = {
    "ENVIRONMENT": "production",
    "DEBUG": False,
    "SECRET_KEY": "s" * 48,
    "ALLOWED_ORIGINS": ["https://a.example"],
    "ALLOWED_HOSTS": ["api.a.example"],
    "DATABASE_URL": "mssql+pyodbc://app:Xk9-real-secret@db.internal/mediate?driver=ODBC+Driver+18+for+SQL+Server",
}


@pytest.fixture
def clean_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The suite exports ENVIRONMENT/RATE_LIMIT_ENABLED; unit-test Settings from scratch."""
    for name in ("ENVIRONMENT", "RATE_LIMIT_ENABLED", "DEBUG", "JWT_ACCEPT_LEGACY_TOKENS"):
        monkeypatch.delenv(name, raising=False)


def _settings(**over):  # type: ignore[no-untyped-def]
    from app.core.config import Settings

    return Settings(_env_file=None, **{**_PROD_OK, **over})


def test_production_config_guard_rejects_dev_defaults(clean_settings_env: None) -> None:
    from app.core.config import Settings

    default_secret = Settings.model_fields["SECRET_KEY"].default
    for bad in (
        {"SECRET_KEY": default_secret},
        {"SECRET_KEY": "short"},
        {"DEBUG": True},
        {"ALLOWED_ORIGINS": ["*"]},
        {"ALLOWED_HOSTS": []},
        {"JWT_ACCEPT_LEGACY_TOKENS": True},
        {"RATE_LIMIT_ENABLED": False},
        {"EXPOSE_API_DOCS": True},
        {"DATABASE_URL": Settings.model_fields["DATABASE_URL"].default},
        {"DATABASE_URL": "mssql+pyodbc://sa:YourStrongPassword123!@prod-db/mediate"},
    ):
        with pytest.raises(ValueError):
            _settings(**bad)
    ok = _settings()
    assert ok.docs_enabled is False and ok.hsts_enabled is True
    assert ok.JWT_ACCEPT_LEGACY_TOKENS is False


def test_staging_guard_applies_core_rules_but_not_host_requirement(clean_settings_env: None) -> None:
    assert _settings(ENVIRONMENT="staging", ALLOWED_HOSTS=[]).ENVIRONMENT == "staging"
    with pytest.raises(ValueError):
        _settings(ENVIRONMENT="staging", DEBUG=True)


def test_environment_is_required_and_has_no_default(clean_settings_env: None) -> None:
    """A deployment that forgets ENVIRONMENT must fail to start instead of running in development mode."""
    from pydantic import ValidationError

    from app.core.config import Settings

    assert Settings.model_fields["ENVIRONMENT"].is_required()
    with pytest.raises(ValidationError):
        Settings(_env_file=None, SECRET_KEY="s" * 48)  # type: ignore[call-arg]


def test_development_defaults_are_explicitly_scoped_to_development(clean_settings_env: None) -> None:
    from app.core.config import Settings

    dev = Settings(_env_file=None, ENVIRONMENT="development")
    assert dev.DEBUG is True and dev.JWT_ACCEPT_LEGACY_TOKENS is True
    assert Settings(_env_file=None, ENVIRONMENT="development", DEBUG=False).DEBUG is False


def test_auth_config_never_returns_credentials_or_demo_accounts(client: TestClient) -> None:
    res = client.get("/api/v1/auth/config")
    assert res.status_code == 200
    assert "demo_accounts" not in res.json()
    for secret in ("Admin@123", "Manager@123", "Mr@123", "password"):
        assert secret not in res.text


def test_create_access_token_honours_custom_expiry() -> None:
    token, expire = create_access_token("5", "MR", session_id="s", expires_delta=timedelta(seconds=30))
    claims = jwt.get_unverified_claims(token)
    assert claims["exp"] - claims["iat"] == 30 and expire > datetime.now(UTC)


def test_scalar_docs_enabled_and_csp_exempt(client: TestClient) -> None:
    res = client.get("/api/v1/scalar")
    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "")
    assert "/api/v1/openapi.json" in res.text
    assert "scalar" in res.text.lower()
    assert "content-security-policy" not in res.headers

    redirect_res = client.get("/scalar", follow_redirects=False)
    assert redirect_res.status_code in (302, 307)
    assert redirect_res.headers.get("location", "").endswith("/api/v1/scalar")
