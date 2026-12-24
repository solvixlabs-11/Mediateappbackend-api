"""Live notification updates over WebSocket: sign-in, limits, ended sessions, what is sent, and polling as before.

Uses the application's own database (the throw-away file of conftest.py), so that requests, tests and the hub each have
their own connection, as in production.
"""

from __future__ import annotations

import itertools
import json
import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.config import get_settings
from app.core.http_security import limiter
from app.core.logging import setup_logging
from app.core.security import create_access_token
from app.db.session import SessionLocal, engine
from app.main import app
from app.modules.auth.models import RefreshToken
from app.modules.auth.repository import AuthRepository
from app.modules.notifications import realtime, ws
from app.modules.notifications.models import Notification, NotificationDelivery
from app.modules.notifications.realtime import hub
from app.modules.notifications.service import NotificationService
from app.modules.users.models import EmployeeProfile, Role, User

URL = "/api/v1/ws/notifications"
API = "/api/v1"
_n = itertools.count(1)


class Person:
    def __init__(self, role: str = "MR") -> None:
        n = next(_n)
        with SessionLocal() as db:
            role_id = db.query(Role.id).filter(Role.code == role).scalar()
            user = User(email=f"rt{n}@test.local", full_name=f"Secret Person {n}", phone=f"92{n:08d}", role_id=role_id,
                        hashed_password="x", is_active=True, registration_code=f"MED{98000 + n}")
            db.add(user)
            db.flush()
            db.add(EmployeeProfile(user_id=user.id))
            db.commit()
            self.id, self.role = user.id, role

    def token(self, *, minutes: float = 15, session: str | None = None, device: str | None = None) -> str:
        """Sign in (a new session unless one is given) and return the access token."""
        if session is None:
            session = str(uuid.uuid4())
            with SessionLocal() as db:
                db.add(RefreshToken(user_id=self.id, token_hash=uuid.uuid4().hex, family_id=session, is_revoked=False,
                                    device_id=device, expires_at=datetime.now(UTC) + timedelta(days=30)))
                db.commit()
        self.session = session
        return create_access_token(self.id, self.role, expires_delta=timedelta(minutes=minutes), session_id=session,
                                   device_id=device)[0]


def tell(*people: Person, kind: str = "LEAVE", title: str = "Secret title") -> str:
    ref = f"customer:DOCTOR:{next(_n)}:CREATED"
    with SessionLocal() as db:
        NotificationService(db).notify([p.id for p in people], notification_type=kind, title=title, body="Secret body",
                                       reference_id=ref)
        db.commit()
    return ref


def wait_for(condition: Callable[[], bool], seconds: float = 3) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


def closed(socket) -> int:
    """Read until the server closes, and return the code."""
    while True:
        message = socket.receive()
        if message["type"] == "websocket.close":
            return message["code"]


@pytest.fixture
def client(people: None) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def people() -> Iterator[None]:
    limiter.reset()
    yield
    with SessionLocal() as db:  # leave no extra active people for other tests
        ids = [i for (i,) in db.query(User.id).filter(User.email.like("rt%@test.local"))]
        db.query(User).filter(User.id.in_(ids)).update({"is_active": False}, synchronize_session=False)
        db.commit()


@contextmanager
def online(client: TestClient, token: str, **kwargs) -> Iterator:
    with client.websocket_connect(URL, **kwargs) as socket:
        socket.send_json({"type": "auth", "token": token})
        first = socket.receive_json()
        assert first["event"] == "ready", first
        socket.ready = first
        yield socket


def refused(client: TestClient, first_message: str) -> int:
    with client.websocket_connect(URL) as socket:
        socket.send_text(first_message)
        return closed(socket)


def auth(token: object) -> str:
    return json.dumps({"type": "auth", "token": token})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------------ signing in
def test_only_a_valid_token_of_an_open_session_gets_in(client: TestClient) -> None:
    p = Person()
    good = p.token()
    with online(client, good) as socket:
        assert socket.ready == {"event": "ready", "unread_count": 0}
    no_session = create_access_token(p.id, "MR")[0]
    bad = {
        "expired": p.token(minutes=-1),
        "forged": good[:-4] + ("AAAA" if good[-4:] != "AAAA" else "BBBB"),
        "no session": no_session,
        "unknown session": p.token(session=str(uuid.uuid4())),
        "someone else's session": Person().token(session=(p.token(), p.session)[1]),
        "empty": "",
    }
    assert {name: refused(client, auth(t)) for name, t in bad.items()} == dict.fromkeys(bad, 4401)


@pytest.mark.parametrize("message", ["", "hello", "[]", "{}", '{"type": "auth"}', auth(5), '{"token": "x"}', auth("x" * 9000)])
def test_anything_but_an_auth_message_is_refused(client: TestClient, message: str) -> None:
    assert refused(client, message) == 4400


def test_a_silent_client_is_closed_after_the_time_limit(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ws.AUTH_SECONDS == 5
    monkeypatch.setattr(ws, "AUTH_SECONDS", 0.2)
    started = time.monotonic()
    with client.websocket_connect(URL) as socket:
        assert closed(socket) == 4408
    assert 0.15 < time.monotonic() - started < 2 and hub.connections() == []


def test_a_token_in_the_address_is_ignored(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "AUTH_SECONDS", 0.2)
    with client.websocket_connect(f"{URL}?token={Person().token()}") as socket:
        assert closed(socket) == 4408


@pytest.mark.parametrize("change", ["inactive", "deleted", "locked", "session_expired"])
def test_the_same_accounts_are_refused_as_by_the_api(client: TestClient, change: str) -> None:
    p = Person()
    token = p.token()
    with SessionLocal() as db:
        user, session = db.get(User, p.id), db.query(RefreshToken).filter(RefreshToken.family_id == p.session).one()
        if change == "inactive":
            user.is_active = False
        elif change == "deleted":
            user.is_deleted = True
        elif change == "locked":
            user.locked_until = datetime.now(UTC) + timedelta(minutes=5)
        else:
            session.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    assert client.get(f"{API}/notifications/summary", headers=bearer(token)).status_code in (401, 403)
    assert refused(client, auth(token)) == 4401


def test_pages_of_other_sites_are_refused_but_the_apps_are_not(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "ALLOWED_ORIGINS", ["https://portal.test"])
    token = Person().token()
    for origin in ("https://portal.test", "http://testserver", None):  # web, mobile app (names this server), other clients
        with online(client, token, headers={"origin": origin} if origin else {}):
            pass
    for origin in ("https://evil.test", "https://portal.test.evil.test", "null"):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(URL, headers={"origin": origin}):
            pass


def test_connection_attempts_are_limited_and_the_feature_can_be_switched_off(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(ws, "CONNECTS_PER_MINUTE", 2)
    for _ in range(2):
        refused(client, "")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(URL):
        pass
    limiter.reset()
    monkeypatch.setattr(get_settings(), "REALTIME_ENABLED", False)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(URL):
        pass


def test_at_most_five_connections_per_person(client: TestClient) -> None:
    p, other = Person(), Person()
    token = p.token()
    with online(client, token), online(client, token), online(client, token), online(client, p.token()), online(client, token) as fifth:
        assert refused(client, auth(token)) == 4429
        with online(client, other.token()):  # a limit per person, not for everybody
            pass
        tell(p)
        assert fifth.receive_json()["event"] == "created"  # the refused one disturbed nobody
        fifth.close()
        wait_for(lambda: len(hub.connections()) == 4)
        with online(client, token):
            pass


# ------------------------------------------------------------------ what is sent
def test_new_notification_reaches_every_connection_of_its_owner_only(client: TestClient) -> None:
    p, other = Person(), Person()
    with online(client, p.token()) as web, online(client, p.token()) as phone, online(client, other.token()) as stranger:
        ref = tell(p)
        with SessionLocal() as db:
            nid = db.query(Notification.id).filter(Notification.reference_id == ref).scalar()
        expected = {"event": "created", "id": nid, "type": "LEAVE", "unread_count": 1}  # exactly this, no content
        assert web.receive_json() == phone.receive_json() == expected
        tell(other)
        assert stranger.receive_json()["unread_count"] == 1  # the first thing the stranger hears is their own


def test_read_remove_and_read_all_are_shown_everywhere(client: TestClient) -> None:
    p = Person()
    token = p.token()
    for _ in range(3):
        tell(p)
    ids = [n["id"] for n in client.get(f"{API}/notifications", headers=bearer(token)).json()]
    with online(client, token) as socket:
        assert socket.ready["unread_count"] == 3
        for _ in range(2):  # the second time changes nothing and sends nothing
            assert client.post(f"{API}/notifications/{ids[0]}/read", headers=bearer(token)).status_code == 200
        assert socket.receive_json() == {"event": "read", "id": ids[0], "unread_count": 2}
        assert client.delete(f"{API}/notifications/{ids[1]}", headers=bearer(token)).status_code == 204
        assert socket.receive_json() == {"event": "removed", "id": ids[1], "unread_count": 1}
        assert client.post(f"{API}/notifications/read-all", headers=bearer(token)).json() == {"marked_read_count": 1}
        assert socket.receive_json() == {"event": "read", "id": None, "unread_count": 0}
        assert client.get(f"{API}/notifications/summary", headers=bearer(token)).json()["unread_count"] == 0


def test_announcement_and_admin_message_arrive(client: TestClient) -> None:
    p, admin = Person(), Person("ADMIN")
    headers = bearer(admin.token())
    with online(client, p.token()) as socket:
        body = {"client_uuid": str(uuid.uuid4()), "audience_type": "USERS", "user_ids": [p.id], "title": "Title", "body": "Body"}
        for _ in range(2):  # repeated by the sender's app
            assert client.post(f"{API}/notifications/broadcasts", headers=headers, json=body).status_code in (200, 201)
        assert socket.receive_json()["type"] == "ANNOUNCEMENT"
        one = {"user_id": p.id, "title": "Direct", "body": "Body", "notification_type": "SYSTEM"}
        made = client.post(f"{API}/notifications", headers=headers, json=one).json()
        assert socket.receive_json() == {"event": "created", "id": made["id"], "type": "SYSTEM", "unread_count": 2}


def test_nothing_is_sent_before_the_commit_or_after_a_rollback(client: TestClient) -> None:
    p = Person()

    def notify(db, ref: str) -> None:
        NotificationService(db).notify([p.id], notification_type="TASK", title="t", body="b", reference_id=ref)

    with online(client, p.token()) as socket:
        with SessionLocal() as db:
            db.get(User, p.id).full_name = "Changed"  # the operation itself
            notify(db, "customer:DOCTOR:900001:CREATED")
            assert db.info[realtime._CHANGES]
            db.rollback()
            assert realtime._CHANGES not in db.info
            notify(db, "customer:DOCTOR:900002:CREATED")
            try:
                with db.begin_nested():
                    raise ValueError  # a part that fails does not lose the rest
            except ValueError:
                pass
            time.sleep(0.2)
            assert not hub._changes
            db.commit()
        assert socket.receive_json()["unread_count"] == 1


def test_many_changes_at_once_need_one_look_up_and_lose_nothing(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    people = [Person() for _ in range(3)]
    look_ups = []
    query = hub._query
    with online(client, people[0].token()) as a, online(client, people[1].token()) as b:
        monkeypatch.setattr(realtime, "COALESCE_SECONDS", 0.5)
        monkeypatch.setattr(hub, "_query", lambda work: (look_ups.append(1), query(work))[1])
        for _ in range(5):
            tell(*people)
        for socket in (a, b):
            got = [socket.receive_json() for _ in range(5)]
            assert len({m["id"] for m in got}) == 5 and got[-1]["unread_count"] == 5
    assert len(look_ups) <= 3


def test_no_database_connection_is_held_while_clients_are_idle(client: TestClient) -> None:
    p = Person()
    token = p.token()
    with online(client, token), online(client, token), online(client, token):
        wait_for(lambda: engine.pool.checkedout() == 0)
        time.sleep(0.2)
        assert engine.pool.checkedout() == 0


def test_a_failing_look_up_neither_breaks_the_operation_nor_the_connection(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, token_of = Person(), Person()
    query, failures = hub._query, [1]

    async def flaky(work):
        if failures:
            failures.pop()
            raise RuntimeError("deadlock")
        return await query(work)

    with online(client, p.token()) as socket, online(client, token_of.token()):
        monkeypatch.setattr(hub, "_query", flaky)
        tell(p)
        assert socket.receive_json()["unread_count"] == 1 and not failures  # tried again


# ------------------------------------------------------------------ sessions that end
@pytest.mark.parametrize("how", ["logout", "own_session_revoked", "logout_all", "admin_revokes_session", "admin_revokes_user",
                                 "force_logout", "deactivated", "device_blocked", "reuse", "locked"])
def test_an_ended_session_is_cut_off_at_once(client: TestClient, how: str) -> None:
    p, admin = Person(), Person("ADMIN")
    device = uuid.uuid4().hex if how == "device_blocked" else None
    token, session = p.token(device=device), p.session
    other_token = p.token()  # another login of the same person
    h, a = bearer(token), bearer(admin.token())
    with online(client, token) as ended, online(client, other_token) as other, online(client, Person().token()) as stranger:
        if how == "logout":
            res = client.post(f"{API}/auth/logout", headers=h, json={})
        elif how == "own_session_revoked":
            with SessionLocal() as db:
                AuthRepository(db).revoke_session(p.id, session)
                db.commit()
            res = None
        elif how == "logout_all":
            res = client.post(f"{API}/auth/logout-all", headers=h)
        elif how == "admin_revokes_session":
            res = client.post(f"{API}/security/sessions/{session}/revoke", headers=a, json={"reason": "test reason"})
        elif how == "admin_revokes_user":
            res = client.post(f"{API}/security/users/{p.id}/revoke-sessions", headers=a, json={"reason": "test reason"})
        elif how == "force_logout":
            res = client.post(f"{API}/users/{p.id}/force-logout", headers=a)
        elif how == "deactivated":
            res = client.patch(f"{API}/users/{p.id}/status", headers=a, json={"is_active": False})
        elif how == "device_blocked":
            from app.modules.security.models import DeviceRegistration

            with SessionLocal() as db:
                row = DeviceRegistration(user_id=p.id, device_id=device, status="ACTIVE")
                db.add(row)
                db.commit()
                pk = row.id
            res = client.post(f"{API}/security/devices/{pk}/block", headers=a, json={"reason": "test reason"})
        elif how == "reuse":
            with SessionLocal() as db:
                AuthRepository(db).revoke_token_family(session)
                db.commit()
            res = None
        else:
            with SessionLocal() as db:
                db.get(User, p.id).locked_until = datetime.now(UTC) + timedelta(minutes=5)
                db.commit()
            res = None
        assert res is None or res.status_code == 200, (res.status_code, res.text)
        started = time.monotonic()
        assert closed(ended) == 4401
        assert time.monotonic() - started < 3
        whole_account = how in ("logout_all", "admin_revokes_user", "force_logout", "deactivated", "locked")
        if whole_account:
            assert closed(other) == 4401
        tell(p)
        if not whole_account:
            assert other.receive_json()["event"] == "created"
        assert len(hub.connections()) == (1 if whole_account else 2)
        stranger.close()


def test_renewing_the_token_keeps_the_connection(client: TestClient) -> None:
    """A refresh revokes the old refresh token of the same session; that must not look like a logout."""
    p = Person()
    with online(client, p.token()) as socket:
        with SessionLocal() as db:
            old = db.query(RefreshToken).filter(RefreshToken.family_id == p.session).one()
            old.is_revoked = True
            db.flush()
            db.add(RefreshToken(user_id=p.id, token_hash=uuid.uuid4().hex, family_id=p.session, is_revoked=False,
                                expires_at=datetime.now(UTC) + timedelta(days=30)))
            db.commit()
        time.sleep(0.3)
        tell(p)
        assert socket.receive_json()["event"] == "created"


def test_an_expired_token_closes_the_connection_unless_it_was_renewed(client: TestClient) -> None:
    p = Person()
    first = p.token(minutes=0.03)  # about two seconds
    with online(client, first) as stale, online(client, first) as renewed:
        renewed.send_json({"type": "auth", "token": p.token(session=p.session)})
        time.sleep(2.2)
        hub.publish([], recheck=True)  # what happens every 60 seconds
        assert closed(stale) == 4401
        tell(p)
        assert renewed.receive_json()["event"] == "created"


def test_a_connection_cannot_change_hands(client: TestClient) -> None:
    p, other = Person(), Person()
    with online(client, p.token()) as socket:
        socket.send_json({"type": "auth", "token": other.token()})
        assert closed(socket) == 4401
    with online(client, p.token()) as socket:
        socket.send_text("anything else")
        assert closed(socket) == 4400
    wait_for(lambda: hub.connections() == [])


def test_sessions_are_checked_every_minute_without_any_event(people: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (realtime.RECHECK_SECONDS, realtime.PING_SECONDS, realtime.MAX_PER_USER) == (60, 30, 5)
    p = Person()
    token = p.token()
    monkeypatch.setattr(realtime, "PING_SECONDS", 0.1)
    monkeypatch.setattr(realtime, "RECHECK_SECONDS", 1.2)
    with TestClient(app) as fast, online(fast, token) as socket:
        with engine.begin() as raw:  # changed outside the application: no hook sees it
            raw.exec_driver_sql("UPDATE refresh_tokens SET is_revoked = 1 WHERE family_id = ?", (p.session,))
        assert socket.receive_json() == {"event": "ping"}
        started = time.monotonic()
        assert closed(socket) == 4401
        assert time.monotonic() - started < 3


def test_a_session_that_cannot_be_checked_for_long_is_closed(people: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(realtime, "PING_SECONDS", 0.1)
    monkeypatch.setattr(realtime, "UNCHECKED_LIMIT_SECONDS", 0.3)
    with TestClient(app) as fast, online(fast, Person().token()) as socket:
        assert closed(socket) == 1013


def test_a_client_that_does_not_read_is_dropped() -> None:
    conn = realtime.Connection(user_id=1, session_id="s", expires_at=time.time() + 60)
    for i in range(realtime.OUTBOX_LIMIT + 5):
        conn.send({"event": "ping", "n": i})
    assert conn.close_code == 1013 and conn.outbox.qsize() == 1 and conn.outbox.get_nowait() is None


# ------------------------------------------------------------------ around it
def test_without_connections_nothing_is_queued_and_the_api_works_as_before(client: TestClient) -> None:
    p = Person()
    token = p.token()
    tell(p)
    assert hub._changes == [] and hub.connections() == []
    assert client.get(f"{API}/notifications/summary", headers=bearer(token)).json() == {"unread_count": 1, "total_count": 1}


def test_live_updates_send_no_push(client: TestClient) -> None:
    p = Person()
    with online(client, p.token()) as socket:
        with SessionLocal() as db:
            NotificationService(db).notify([p.id], notification_type="LEAVE", title="t", body="b", reference_id="leave:990001:APPROVED")
            db.commit()
        assert socket.receive_json()["event"] == "created"
        with SessionLocal() as db:
            row = db.query(NotificationDelivery).join(Notification).filter(Notification.user_id == p.id).one()
            assert (row.status, row.error_code) == ("SKIPPED", "PUSH_OFF")


def test_debug_logging_does_not_show_the_token(caplog: pytest.LogCaptureFixture) -> None:
    setup_logging()
    caplog.set_level(logging.DEBUG)
    log = logging.getLogger("uvicorn.error")
    level = log.level
    log.setLevel(logging.DEBUG)
    try:
        log.addHandler(caplog.handler)
        log.debug("< %s", "TEXT 'secret-token'")  # how uvicorn's WebSocket code prints a message
        log.debug("= connection is OPEN")
    finally:
        log.removeHandler(caplog.handler)
        log.setLevel(level)
    assert "connection is OPEN" in caplog.text and "secret-token" not in caplog.text
