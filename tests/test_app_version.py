"""App version management: lifecycle, policy, version check, visibility, permissions, audit and adoption."""

from __future__ import annotations

import datetime as dt
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.dialects import mssql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.modules.audit.service import AuditService
from app.modules.common.models import AuditLog
from app.modules.releases import version_service
from app.modules.releases.models import AppRelease, AppVersionPolicy
from app.modules.security.models import DeviceRegistration

BASE = "/api/v1/app-version"
LIVE = {"confirm_live": True}
WHY = {"reason": "Faulty build"}
Headers = dict[str, str]


@pytest.fixture(autouse=True)
def clean_releases(db_session: Session) -> Generator[None, None, None]:
    """The in-memory database is shared by the whole suite: leave nothing behind (old notes are not touched)."""

    def clean() -> None:
        db_session.rollback()
        db_session.query(AppVersionPolicy).delete()
        db_session.query(AppRelease).delete()
        db_session.query(DeviceRegistration).update({"app_version_code": None})
        db_session.commit()

    clean()
    yield
    clean()


def _body(code: int | None = 3, name: str = "1.0.2", **extra: object) -> dict[str, object]:
    return {"platform": "ANDROID", "version_name": name, "version_code": code, "title": "Field update",
            "summary": "Faster visits", "release_notes": ["विज़िट अब तेज़", "Fixes"], **extra}


def _web(name: str = "1.0.0", **extra: object) -> dict[str, object]:
    return {"platform": "WEB", "version_name": name, "title": "Web update", "summary": "New pages", **extra}


def _draft(client: TestClient, admin: Headers, body: dict[str, object]) -> int:
    res = client.post(f"{BASE}/releases", json=body, headers=admin)
    assert res.status_code == 201, res.text
    assert res.json()["status"] == "DRAFT"
    return int(res.json()["id"])


def _publish(client: TestClient, admin: Headers, code: int, name: str, update_type: str = "OPTIONAL") -> int:
    rid = _draft(client, admin, _body(code, name, update_type=update_type))
    res = client.post(f"{BASE}/releases/{rid}/publish", json=LIVE, headers=admin)
    assert res.status_code == 200, res.text
    return rid


def _check(client: TestClient, headers: Headers, code: int) -> dict[str, object]:
    res = client.get(f"{BASE}/check", params={"platform": "ANDROID", "version_code": code}, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _set_minimum(client: TestClient, admin: Headers, code: int | None):
    return client.put(f"{BASE}/policies/ANDROID", headers=admin,
                      json={"minimum_version_code": code, "reason": "Old API retired"})


def _policy(client: TestClient, admin: Headers, platform: str = "ANDROID") -> dict[str, object]:
    return next(p for p in client.get(f"{BASE}/policies", headers=admin).json() if p["platform"] == platform)


# ----------------------------------------------------------------------------------------------- check


def test_nothing_published_means_no_update(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    _draft(client, admin_headers, _body(9, "9.0.0"))  # a draft must not be announced
    out = _check(client, mr_headers, 1)
    assert (out["update_status"], out["is_supported"], out["latest"]) == ("UP_TO_DATE", True, None)


def test_optional_update_and_no_update(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    _publish(client, admin_headers, 3, "1.0.2")
    old = _check(client, mr_headers, 2)
    assert (old["update_status"], old["is_supported"]) == ("OPTIONAL", True)
    assert old["store_url"] == "https://play.google.com/store/apps/details?id=com.mediatehealthcare.mrapp"
    latest = old["latest"]
    assert latest["version_code"] == 3 and latest["release_notes"][0] == "विज़िट अब तेज़"
    assert latest["created_by"] is None and latest["published_by_name"] is None  # Admin details stay with Admins
    for code in (3, 4):  # the latest version, and a newer build from a Play test track
        assert _check(client, mr_headers, code)["update_status"] == "UP_TO_DATE"


def test_mandatory_release_raises_the_minimum(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    _publish(client, admin_headers, 3, "1.0.2", "MANDATORY")
    out = _check(client, mr_headers, 2)
    assert (out["update_status"], out["is_supported"], out["minimum_version_code"]) == ("MANDATORY", False, 3)
    # A later optional release keeps the minimum: 2 stays unsupported, 3 may wait
    _publish(client, admin_headers, 4, "1.0.3")
    assert _check(client, mr_headers, 2)["update_status"] == "MANDATORY"
    assert _check(client, mr_headers, 3)["update_status"] == "OPTIONAL"


@pytest.mark.parametrize("params", [
    {"platform": "ANDROID"}, {"platform": "ANDROID", "version_code": 0}, {"platform": "ANDROID", "version_code": -1},
    {"platform": "ANDROID", "version_code": "abc"}, {"platform": "ANDROID", "version_code": 2_100_000_001},
    {"platform": "IOS", "version_code": 1},
])
def test_check_refuses_invalid_input(client: TestClient, mr_headers: Headers, params: dict[str, object]) -> None:
    assert client.get(f"{BASE}/check", params=params, headers=mr_headers).status_code == 422


# ------------------------------------------------------------------------------------- drafts & publish


@pytest.mark.parametrize("change", [
    {"version_code": None}, {"version_code": 0}, {"version_code": -5}, {"version_code": 2_100_000_001},
    {"version_name": "v1.2"}, {"version_name": "1.2.3-beta"}, {"title": "  "}, {"summary": "हिंदी सारांश"},
    {"update_type": "FORCED"}, {"build_id": "abc"}, {"play_store_url": "https://evil.example"},
    {"apk_download_url": "https://evil.example/a.apk"}, {"status": "PUBLISHED"},
])
def test_invalid_android_draft_is_refused(client: TestClient, admin_headers: Headers, change: dict[str, object]) -> None:
    res = client.post(f"{BASE}/releases", json={**_body(), **change}, headers=admin_headers)
    assert res.status_code == 422, res.text


def test_version_code_is_never_reused(client: TestClient, admin_headers: Headers, db_session: Session) -> None:
    rid = _draft(client, admin_headers, _body(5, "1.1.0"))
    assert client.post(f"{BASE}/releases", json=_body(5, "1.2.0"), headers=admin_headers).status_code == 409
    other = _draft(client, admin_headers, _body(6, "1.2.0"))
    res = client.put(f"{BASE}/releases/{other}", headers=admin_headers,
                     json={k: v for k, v in _body(5, "1.2.0").items() if k != "platform"})
    assert res.status_code == 409
    assert client.post(f"{BASE}/releases/{rid}/retire", json=WHY, headers=admin_headers).status_code == 200
    assert client.post(f"{BASE}/releases", json=_body(5, "1.1.0"), headers=admin_headers).status_code == 409
    # The database itself refuses it too, should two requests ever pass the check together
    row = db_session.get(AppRelease, rid)
    db_session.add(AppRelease(version="1.1.0", title="t", summary="s", release_date=row.release_date,
                              platform="ANDROID", version_code=5, status="DRAFT", is_published=False))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_race_on_the_same_version_code_answers_409(
    client: TestClient, admin_headers: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draft(client, admin_headers, _body(5, "1.1.0"))
    monkeypatch.setattr(version_service.VersionService, "_check_newer", lambda *a, **k: None)
    assert client.post(f"{BASE}/releases", json=_body(5, "1.1.0"), headers=admin_headers).status_code == 409


def test_older_version_cannot_be_published(client: TestClient, admin_headers: Headers) -> None:
    old = _draft(client, admin_headers, _body(4, "1.0.4"))
    latest = _publish(client, admin_headers, 5, "1.1.0")
    assert client.post(f"{BASE}/releases/{old}/publish", json=LIVE, headers=admin_headers).status_code == 409
    assert client.post(f"{BASE}/releases", json=_body(3, "1.2.0"), headers=admin_headers).status_code == 409
    assert client.post(f"{BASE}/releases", json=_body(6, "1.0.9"), headers=admin_headers).status_code == 409
    # Withdrawing 5 does not make 4 publishable: phones that already have 5 could never install it
    assert client.post(f"{BASE}/releases/{latest}/deactivate", json=WHY, headers=admin_headers).status_code == 200
    assert client.post(f"{BASE}/releases/{old}/publish", json=LIVE, headers=admin_headers).status_code == 409
    assert _policy(client, admin_headers)["latest_release"] is None


def test_draft_can_be_edited_until_it_is_published(client: TestClient, admin_headers: Headers) -> None:
    rid = _draft(client, admin_headers, _body(3, "1.0.2"))
    edit = {k: v for k, v in _body(4, "1.0.3", title="Better title").items() if k != "platform"}
    res = client.put(f"{BASE}/releases/{rid}", json=edit, headers=admin_headers)
    assert res.status_code == 200 and (res.json()["version_code"], res.json()["title"]) == (4, "Better title")
    assert client.post(f"{BASE}/releases/{rid}/publish", json={}, headers=admin_headers).status_code == 422
    assert client.post(f"{BASE}/releases/{rid}/publish", json={"confirm_live": False},
                       headers=admin_headers).status_code == 422
    assert client.post(f"{BASE}/releases/{rid}/publish", json=LIVE, headers=admin_headers).status_code == 200
    assert client.put(f"{BASE}/releases/{rid}", json=edit, headers=admin_headers).status_code == 409
    assert client.post(f"{BASE}/releases/{rid}/publish", json=LIVE, headers=admin_headers).status_code == 409


# ------------------------------------------------------------------------------- deactivate, retire, policy


def test_deactivate_falls_back_and_can_be_undone(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    _publish(client, admin_headers, 3, "1.0.2")
    bad = _publish(client, admin_headers, 4, "1.0.3")
    res = client.post(f"{BASE}/releases/{bad}/deactivate", json=WHY, headers=admin_headers)
    assert (res.json()["status"], res.json()["is_latest"]) == ("DEACTIVATED", False)
    assert _check(client, mr_headers, 3)["update_status"] == "UP_TO_DATE"
    assert _check(client, mr_headers, 2)["latest"]["version_code"] == 3
    assert client.post(f"{BASE}/releases/{bad}/deactivate", json=WHY, headers=admin_headers).status_code == 409
    assert client.post(f"{BASE}/releases/{bad}/publish", json=LIVE, headers=admin_headers).status_code == 200
    assert _check(client, mr_headers, 3)["update_status"] == "OPTIONAL"


def test_deactivate_never_strands_users_below_the_minimum(client: TestClient, admin_headers: Headers) -> None:
    _publish(client, admin_headers, 3, "1.0.2")
    bad = _publish(client, admin_headers, 4, "1.0.3", "MANDATORY")
    url = f"{BASE}/releases/{bad}/deactivate"
    assert client.post(url, json=WHY, headers=admin_headers).status_code == 409
    assert _policy(client, admin_headers)["latest_release"]["version_code"] == 4
    assert _set_minimum(client, admin_headers, 3).status_code == 200
    assert client.post(url, json=WHY, headers=admin_headers).status_code == 200
    # ... nor when no release would be left at all
    last = _policy(client, admin_headers)["latest_release"]["id"]
    assert client.post(f"{BASE}/releases/{last}/deactivate", json=WHY, headers=admin_headers).status_code == 409


def test_retire_is_final_and_never_hits_the_latest(client: TestClient, admin_headers: Headers) -> None:
    first = _publish(client, admin_headers, 3, "1.0.2")
    assert client.post(f"{BASE}/releases/{first}/retire", json=WHY, headers=admin_headers).status_code == 409
    _publish(client, admin_headers, 4, "1.0.3")
    assert client.post(f"{BASE}/releases/{first}/retire", json=WHY, headers=admin_headers).status_code == 200
    for action, body in (("retire", WHY), ("deactivate", WHY), ("publish", LIVE)):
        assert client.post(f"{BASE}/releases/{first}/{action}", json=body, headers=admin_headers).status_code == 409


def test_minimum_version_policy(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    assert _set_minimum(client, admin_headers, 1).status_code == 409  # nothing published to update to
    _publish(client, admin_headers, 5, "1.1.0")
    assert _set_minimum(client, admin_headers, 6).status_code == 409
    assert _set_minimum(client, admin_headers, 0).status_code == 422
    assert _set_minimum(client, admin_headers, 4).status_code == 200
    assert [_check(client, mr_headers, c)["update_status"] for c in (3, 4, 5)] == ["MANDATORY", "OPTIONAL", "UP_TO_DATE"]
    assert _set_minimum(client, admin_headers, None).status_code == 200
    assert _check(client, mr_headers, 3)["update_status"] == "OPTIONAL"


@pytest.mark.parametrize("platform,body", [
    ("ANDROID", {"minimum_version_code": 1}),  # no reason
    ("ANDROID", {"reason": "Nothing to change"}),
    ("ANDROID", {"notify_enabled": None, "reason": "Not a value"}),
    ("WEB", {"minimum_version_code": 1, "reason": "Web has none"}),
])
def test_invalid_policy_change(client: TestClient, admin_headers: Headers, platform: str, body: dict[str, object]) -> None:
    assert client.put(f"{BASE}/policies/{platform}", json=body, headers=admin_headers).status_code == 422


def test_web_release(client: TestClient, admin_headers: Headers, mgr_headers: Headers) -> None:
    for wrong in ({"version_code": 1}, {"update_type": "MANDATORY"}):
        assert client.post(f"{BASE}/releases", json=_web(**wrong), headers=admin_headers).status_code == 422
    rid = _draft(client, admin_headers, _web())
    assert client.post(f"{BASE}/releases", json=_web(), headers=admin_headers).status_code == 409
    publish = f"{BASE}/releases/{rid}/publish"
    assert client.post(publish, json=LIVE, headers=admin_headers).status_code == 422  # no deployed build named
    edit = {k: v for k, v in _web(build_id="3780234-20261226").items() if k != "platform"}
    assert client.put(f"{BASE}/releases/{rid}", json=edit, headers=admin_headers).status_code == 200
    before = client.get(f"{BASE}/check", params={"platform": "WEB"}, headers=mgr_headers).json()
    assert before["latest"] is None  # a draft is never reported as deployed
    assert client.post(publish, json=LIVE, headers=admin_headers).status_code == 200
    out = client.get(f"{BASE}/check", params={"platform": "WEB"}, headers=mgr_headers).json()
    assert (out["update_status"], out["latest"]["build_id"], out["store_url"]) == ("NOT_EVALUATED", "3780234-20261226", None)
    off = client.put(f"{BASE}/policies/WEB", json={"notify_enabled": False, "reason": "Quiet week"}, headers=admin_headers)
    assert off.status_code == 200 and off.json()["notify_enabled"] is False
    assert _policy(client, admin_headers)["notify_enabled"] is True  # the other platform is unaffected


# ------------------------------------------------------------------------------ history and visibility


def test_history_hides_unpublished_releases_from_non_admins(
    client: TestClient, admin_headers: Headers, mr_headers: Headers, mgr_headers: Headers
) -> None:
    live = _publish(client, admin_headers, 3, "1.0.2")
    bad = _publish(client, admin_headers, 4, "1.0.3")
    client.post(f"{BASE}/releases/{bad}/deactivate", json=WHY, headers=admin_headers)
    draft = _draft(client, admin_headers, _body(5, "1.1.0"))

    history = client.get(f"{BASE}/releases", headers=admin_headers).json()
    assert [(r["id"], r["status"], r["is_latest"]) for r in history["items"]] == [
        (draft, "DRAFT", False), (bad, "DEACTIVATED", False), (live, "PUBLISHED", True)]
    assert history["items"][2]["published_by_name"]
    assert client.get(f"{BASE}/releases", params={"status": "DRAFT"}, headers=admin_headers).json()["total"] == 1
    for headers in (mr_headers, mgr_headers):
        assert [r["id"] for r in client.get(f"{BASE}/releases", headers=headers).json()["items"]] == [live]
        assert client.get(f"{BASE}/releases", params={"status": "DRAFT"}, headers=headers).json()["total"] == 0
        for hidden in (draft, bad):
            assert client.get(f"{BASE}/releases/{hidden}", headers=headers).status_code == 404
            assert client.get(f"/api/v1/releases/{hidden}", headers=headers).status_code == 404
        # the older What's New API had the leak: is_published=false or no filter returned drafts to everyone
        for params in ({}, {"is_published": False}):
            items = client.get("/api/v1/releases", params=params, headers=headers).json()["items"]
            assert [r["id"] for r in items] == [live]
    assert client.get("/api/v1/releases", headers=admin_headers).json()["total"] == 3


def test_old_notes_stay_untouched_and_outside_version_management(
    client: TestClient, admin_headers: Headers, mr_headers: Headers, db_session: Session
) -> None:
    note = AppRelease(version="v2.2.0", title="Old note", release_date=dt.date(2026, 11, 21), summary="Old text",
                      apk_download_url="https://old.example/a.apk", is_published=True)
    db_session.add(note)
    db_session.commit()
    note_id = note.id
    assert client.get(f"{BASE}/releases", headers=admin_headers).json()["total"] == 0
    for action, body in (("publish", LIVE), ("deactivate", WHY), ("retire", WHY)):
        assert client.post(f"{BASE}/releases/{note_id}/{action}", json=body, headers=admin_headers).status_code == 404
    _publish(client, admin_headers, 3, "1.0.2")  # lower than the note's "2.2.0", which must not count
    assert client.get(f"/api/v1/releases/{note_id}", headers=mr_headers).json()["title"] == "Old note"


# ---------------------------------------------------------------------------------------- permissions


def test_only_admins_manage_releases(
    client: TestClient, admin_headers: Headers, mr_headers: Headers, mgr_headers: Headers
) -> None:
    rid = _draft(client, admin_headers, _body())
    edit = {k: v for k, v in _body().items() if k != "platform"}
    calls = [
        ("POST", "/releases", _body(7, "2.0.0")), ("PUT", f"/releases/{rid}", edit),
        ("POST", f"/releases/{rid}/publish", LIVE), ("POST", f"/releases/{rid}/deactivate", WHY),
        ("POST", f"/releases/{rid}/retire", WHY),
        ("PUT", "/policies/ANDROID", {"minimum_version_code": 1, "reason": "Not allowed"}),
        ("GET", "/policies", None), ("GET", "/adoption", None),
    ]
    for method, path, body in calls:
        for headers in (mr_headers, mgr_headers):
            assert client.request(method, BASE + path, json=body, headers=headers).status_code == 403, (method, path)
        assert client.request(method, BASE + path, json=body).status_code in (401, 403), (method, path)
    for path in ("/check?version_code=1", "/releases"):
        assert client.get(BASE + path).status_code in (401, 403)
    assert client.get(f"{BASE}/releases/{rid}", headers=admin_headers).json()["status"] == "DRAFT"


def test_admin_check_does_not_rely_on_the_role_policy_alone(
    client: TestClient, mgr_headers: Headers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if someone opened the route in core/rbac.py by mistake, the endpoint itself still refuses."""
    monkeypatch.setattr("app.core.rbac.is_allowed", lambda *a: True)
    assert client.post(f"{BASE}/releases", json=_body(), headers=mgr_headers).status_code == 403


# ------------------------------------------------------------------------------------ audit and atomicity


def _logs(db: Session) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.module == "APP_VERSION").order_by(AuditLog.id)).all())


def test_every_admin_action_is_audited_once(client: TestClient, admin_headers: Headers, db_session: Session) -> None:
    start = len(_logs(db_session))
    generic = db_session.query(AuditLog).filter(AuditLog.module == "ADMIN").count()
    rid = _publish(client, admin_headers, 3, "1.0.2", "MANDATORY")
    _set_minimum(client, admin_headers, None)
    client.post(f"{BASE}/releases/{rid}/deactivate", json=WHY, headers=admin_headers)
    client.post(f"{BASE}/releases/{rid}/retire", json=WHY, headers=admin_headers)
    logs = _logs(db_session)[start:]
    assert [log.action for log in logs] == ["CREATE", "PUBLISH", "POLICY_UPDATE", "DEACTIVATE", "RETIRE"]
    assert all(log.user_id and log.entity_id for log in logs)
    assert '"minimum_version_code": null' in logs[1].before_json and '"minimum_version_code": 3' in logs[1].after_json
    assert logs[3].details == "reason=Faulty build"
    assert db_session.query(AuditLog).filter(AuditLog.module == "ADMIN").count() == generic


def test_failed_publish_changes_nothing(
    client: TestClient, admin_headers: Headers, db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _publish(client, admin_headers, 3, "1.0.2")
    rid = _draft(client, admin_headers, _body(4, "1.0.3", update_type="MANDATORY"))

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit storage failed")

    with monkeypatch.context() as patch:
        patch.setattr(AuditService, "record", broken)
        with pytest.raises(RuntimeError):
            client.post(f"{BASE}/releases/{rid}/publish", json=LIVE, headers=admin_headers)
    db_session.rollback()  # what closing the request's session does in the running app
    assert client.get(f"{BASE}/releases/{rid}", headers=admin_headers).json()["status"] == "DRAFT"
    policy = _policy(client, admin_headers)
    assert (policy["latest_release"]["version_code"], policy["minimum_version_code"]) == (3, None)


def test_policy_lock_reaches_sql_server() -> None:
    """SQLAlchemy drops FOR UPDATE for SQL Server, so the lock must be a table hint. (SQL text only.)"""
    seen = []

    class FakeSession:
        def scalar(self, stmt):
            seen.append(str(stmt.compile(dialect=mssql.dialect())))
            return AppVersionPolicy(platform="ANDROID")

    version_service.VersionService(FakeSession(), None)._lock_policy("ANDROID")  # type: ignore[arg-type]
    assert "WITH (UPDLOCK, HOLDLOCK)" in seen[0]


# ------------------------------------------------------------------------------------------- adoption


def _report(client: TestClient, headers: Headers, **body: object) -> dict[str, object]:
    res = client.post("/api/v1/security/device-status", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _row(client: TestClient, admin: Headers, **params: object) -> dict[str, object]:
    out = client.get(f"{BASE}/adoption", params={"page_size": 200, **params}, headers=admin).json()
    return next(r for r in out["items"] if r["user_name"] == _row.mr_name)  # type: ignore[attr-defined]


def test_adoption_report(client: TestClient, admin_headers: Headers, mr_headers: Headers) -> None:
    _row.mr_name = client.get("/api/v1/auth/me", headers=mr_headers).json()["full_name"]  # type: ignore[attr-defined]
    _publish(client, admin_headers, 5, "1.1.0")

    _report(client, mr_headers, app_version="1.0.1")  # an app from before this feature
    assert (_row(client, admin_headers)["state"], _row(client, admin_headers)["version_name"]) == ("NOT_REPORTED", "1.0.1")
    _report(client, mr_headers, app_version="1.0.2", app_version_code=3, debug_build=True)
    row = _row(client, admin_headers)
    assert (row["version_name"], row["version_code"], row["state"]) == ("1.0.2", 3, "OUTDATED")
    assert row["last_reported_at"]
    assert not {"device_id", "model", "last_ip"} & row.keys()

    _report(client, mr_headers, app_version="1.0.2", debug_build=True)  # same version, no code: still known
    assert _row(client, admin_headers)["version_code"] == 3
    # Preview: how many people a new minimum would hit, without changing anything
    assert _row(client, admin_headers, preview_minimum=4)["state"] == "UNSUPPORTED"
    assert _policy(client, admin_headers)["minimum_version_code"] is None

    out = client.get(f"{BASE}/adoption", params={"state": "OUTDATED"}, headers=admin_headers).json()
    summary = out["summary"]
    assert summary["outdated"] == out["total"] == 1
    assert summary["total_users"] == sum(summary[k] for k in ("up_to_date", "outdated", "unsupported", "not_reported"))
    assert {"version_name": "1.0.2", "version_code": 3, "users": 1} in out["versions"]
    none = client.get(f"{BASE}/adoption", params={"search": "no such person"}, headers=admin_headers).json()
    assert (none["total"], none["summary"]) == (0, summary)

    _report(client, mr_headers, app_version="1.1.0", app_version_code=5)
    assert _row(client, admin_headers)["state"] == "UP_TO_DATE"
    _report(client, mr_headers, app_version="1.2.0")  # another version without a code: the old code is dropped
    assert _row(client, admin_headers)["version_code"] is None


@pytest.mark.parametrize("bad", [0, -1, "abc", 10**12, True, 1.5])
def test_bad_version_code_never_blocks_the_security_report(client: TestClient, mr_headers: Headers, bad: object) -> None:
    _report(client, mr_headers, app_version="1.0.1", app_version_code=bad)


def test_reported_version_has_no_effect_on_access(
    client: TestClient, admin_headers: Headers, mr_headers: Headers
) -> None:
    _publish(client, admin_headers, 5, "1.1.0", "MANDATORY")
    old = _report(client, mr_headers, app_version="1.0.0", app_version_code=1)
    new = _report(client, mr_headers, app_version="1.1.0", app_version_code=5)
    assert old == new and old["submissions_allowed"] is True
    _report(client, mr_headers, app_version="1.0.0", app_version_code=1)
    assert client.get("/api/v1/auth/me", headers=mr_headers).status_code == 200
