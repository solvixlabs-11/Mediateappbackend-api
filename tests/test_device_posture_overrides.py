"""Debug-build exemptions, device-level mock location and the posture policy shown to the app."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.security import guard
from app.modules.security.models import DeviceRegistration, SecurityEvent
from tests.test_security_hardening import PUNE, _mr_session, settings

STATUS = "/api/v1/security/device-status"
CHECK_IN = "/api/v1/attendance/check-in"


@pytest.fixture
def mode(monkeypatch: pytest.MonkeyPatch):
    """Flip a setting for one test (restored automatically)."""

    def _set(name: str, value) -> None:
        monkeypatch.setattr(settings, name, value)

    return _set


def _report(client: TestClient, headers: dict[str, str], **body) -> dict:
    res = client.post(STATUS, json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_debug_build_is_exempt_from_developer_options_outside_production(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    mode("ENVIRONMENT", "development")
    mode("ALLOW_DEBUG_BUILD_OVERRIDES", True)
    headers, dev, _ = _mr_session(client, admin_headers)

    policy = _report(client, headers, developer_options=True, usb_debugging=True, debug_build=True,
                     app_version="1.0.0")
    assert policy["debug_overrides_allowed"] is True
    assert policy["submissions_allowed"] is True
    assert "DEVELOPER_OPTIONS_ENABLED" in policy["flagged_reasons"]
    row = db_session.query(DeviceRegistration).filter(DeviceRegistration.device_id == dev["device_id"]).one()
    assert row.app_version == "1.0.0+debug" and row.developer_options is True  # the truth is stored

    assert client.post(CHECK_IN, json=PUNE, headers=headers).status_code in (200, 201)


def test_debug_build_is_not_exempt_in_production(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    mode("ALLOW_DEBUG_BUILD_OVERRIDES", True)
    headers, dev, _ = _mr_session(client, admin_headers)
    mode("ENVIRONMENT", "production")

    policy = _report(client, headers, developer_options=True, debug_build=True)
    assert policy["debug_overrides_allowed"] is False
    assert policy["submissions_allowed"] is False
    assert "DEVELOPER_OPTIONS_ENABLED" in policy["blocking_reasons"]
    assert (
        db_session.query(SecurityEvent)
        .filter(SecurityEvent.event_type == "DEBUG_BUILD_IN_PRODUCTION", SecurityEvent.device_id == dev["device_id"])
        .count()
        == 1
    )
    res = client.post(CHECK_IN, json=PUNE, headers=headers)
    assert res.status_code == 403 and res.headers["X-Error-Code"] == "DEVICE_DEVELOPER_OPTIONS_ENABLED"


def test_release_build_cannot_claim_exemption_by_version_text(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, mode
) -> None:
    """The +debug marker comes only from `debug_build`; a release report clears it."""
    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    mode("ENVIRONMENT", "development")
    headers, dev, _ = _mr_session(client, admin_headers)
    _report(client, headers, developer_options=True, debug_build=True, app_version="1.0.0")
    policy = _report(client, headers, developer_options=True, debug_build=False, app_version="1.0.0+debug")
    assert policy["submissions_allowed"] is False
    row = db_session.query(DeviceRegistration).filter(DeviceRegistration.device_id == dev["device_id"]).one()
    assert row.app_version == "1.0.0"


def test_overrides_can_be_switched_off_on_non_production(
    client: TestClient, admin_headers: dict[str, str], mode
) -> None:
    mode("DEVELOPER_OPTIONS_POLICY", "BLOCK")
    mode("ENVIRONMENT", "staging")
    mode("ALLOW_DEBUG_BUILD_OVERRIDES", False)
    headers, _, _ = _mr_session(client, admin_headers)
    policy = _report(client, headers, developer_options=True, debug_build=True)
    assert policy["debug_overrides_allowed"] is False and policy["submissions_allowed"] is False


@pytest.mark.parametrize("action,expected_status", [("FLAG", (200, 201)), ("BLOCK", (403,))])
def test_device_level_mock_location_follows_admin_setting(
    client: TestClient, admin_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch, action, expected_status
) -> None:
    monkeypatch.setattr(guard, "mock_location_action", lambda db: action)
    headers, _, _ = _mr_session(client, admin_headers)
    policy = _report(client, headers, mock_location_enabled=True)
    key = "blocking_reasons" if action == "BLOCK" else "flagged_reasons"
    assert "MOCK_LOCATION_ENABLED" in policy[key]
    res = client.post(CHECK_IN, json=PUNE, headers=headers)
    assert res.status_code in expected_status, res.text
    if action == "BLOCK":
        assert res.headers["X-Error-Code"] == "DEVICE_MOCK_LOCATION_ENABLED"


def test_today_endpoint_uses_ist_day(client: TestClient, admin_headers: dict[str, str]) -> None:
    from app.core.timezone import ist_today

    headers, _, _ = _mr_session(client, admin_headers)
    created = client.post(CHECK_IN, json=PUNE, headers=headers)
    assert created.status_code in (200, 201)
    today = client.get("/api/v1/attendance/today", headers=headers).json()
    assert today is not None and today["date"] == ist_today().isoformat()


def test_debug_build_exemption_defaults_on_only_in_development(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import Settings
    from tests.test_security_hardening import _PROD_OK

    for name in ("ENVIRONMENT", "RATE_LIMIT_ENABLED", "DEBUG", "JWT_ACCEPT_LEGACY_TOKENS", "ALLOW_DEBUG_BUILD_OVERRIDES"):
        monkeypatch.delenv(name, raising=False)  # the suite exports some of these; build Settings from scratch

    assert Settings(_env_file=None, ENVIRONMENT="development").ALLOW_DEBUG_BUILD_OVERRIDES is True
    assert Settings(_env_file=None, ENVIRONMENT="development",
                    ALLOW_DEBUG_BUILD_OVERRIDES=False).ALLOW_DEBUG_BUILD_OVERRIDES is False
    staging = {**_PROD_OK, "ENVIRONMENT": "staging"}
    assert Settings(_env_file=None, **staging).ALLOW_DEBUG_BUILD_OVERRIDES is False  # must opt in
    assert Settings(_env_file=None, **{**staging, "ALLOW_DEBUG_BUILD_OVERRIDES": True}).ALLOW_DEBUG_BUILD_OVERRIDES is True
    assert Settings(_env_file=None, **_PROD_OK).ALLOW_DEBUG_BUILD_OVERRIDES is False
