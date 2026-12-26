"""Push outbox and delivery worker, against a simulated Expo: no test here can reach the network."""

from __future__ import annotations

import itertools
import json
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.main import app
from app.modules.attendance import scheduler as reminder_scheduler
from app.modules.auth.models import RefreshToken
from app.modules.notifications import delivery, push, worker
from app.modules.notifications.broadcasts import BroadcastService
from app.modules.notifications.delivery import DeliveryWorker
from app.modules.notifications.models import DeviceToken, Notification, NotificationDelivery
from app.modules.notifications.schemas import BroadcastCreate
from app.modules.notifications.service import NotificationService
from app.modules.settings.models import AppSetting
from app.modules.users.models import Role, User
from tests.conftest import TestingSessionLocal

_n = itertools.count(1)


def ok(_message: dict) -> dict:
    return {"status": "ok", "id": str(uuid.uuid4())}


def error(code: str, text: str = "") -> dict:
    return {"status": "error", "message": text or f"refused: {code}", "details": {"error": code}}


class Expo:
    """Answers like Expo's push service and remembers every request."""

    def __init__(self) -> None:
        self.sends: list[list[dict]] = []
        self.receipt_requests: list[list[str]] = []
        self.ticket: Callable[[dict], dict] = ok
        self.receipts: dict[str, dict] = {}
        self.before: Callable[[], httpx.Response | None] = lambda: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        if str(request.url) == push.RECEIPTS_URL:
            self.receipt_requests.append(payload["ids"])
            return httpx.Response(200, json={"data": {i: self.receipts[i] for i in payload["ids"] if i in self.receipts}})
        assert str(request.url) == push.SEND_URL
        self.sends.append(payload)
        special = self.before()
        return special or httpx.Response(200, json={"data": [self.ticket(m) for m in payload]})

    @property
    def calls(self) -> int:
        return len(self.sends) + len(self.receipt_requests)

    @property
    def sent_to(self) -> list[str]:
        return [m["to"] for request in self.sends for m in request]


class World:
    def __init__(self, db: Session, expo: Expo) -> None:
        self.db, self.expo = db, expo
        self.now = datetime.utcnow() + timedelta(seconds=1)
        self.people: list[int] = []
        self.worker = self.new_worker()

    def new_worker(self) -> DeliveryWorker:
        return DeliveryWorker(TestingSessionLocal, lambda: self.now)

    def switch(self, value: str) -> None:
        row = self.db.query(AppSetting).filter(AppSetting.key == push.SETTING_KEY).first()
        if row is None:
            row = AppSetting(key=push.SETTING_KEY, group="NOTIFICATIONS", value_type="SELECT")
            self.db.add(row)
        row.value = value
        self.db.commit()

    def person(self, *, token: str | None = None) -> int:
        """Someone signed in on a phone that has registered its push token."""
        n = next(_n)
        role = self.db.query(Role).filter(Role.code == "MR").one()
        user = User(email=f"pd{n}@test.local", full_name=f"Secret Name {n}", phone=f"93{n:08d}", role_id=role.id,
                    hashed_password="x", is_active=True, registration_code=f"MED{97000 + n}")
        self.db.add(user)
        self.db.flush()
        session, phone = str(uuid.uuid4()), uuid.uuid4().hex
        self.db.add(RefreshToken(user_id=user.id, token_hash=uuid.uuid4().hex, family_id=session, device_id=phone,
                                 is_revoked=False, expires_at=datetime.now(UTC) + timedelta(days=30)))
        self.db.add(DeviceToken(user_id=user.id, token=token or f"ExponentPushToken[{uuid.uuid4().hex[:22]}]",
                                platform="ANDROID", session_id=session, device_id=phone))
        self.db.commit()
        self.people.append(user.id)
        return user.id

    def tell(self, *user_ids: int, ref: str | None = None, kind: str = "LEAVE") -> str:
        ref = ref or f"leave:{900_000 + next(_n)}:APPROVED"
        NotificationService(self.db).notify(
            user_ids, notification_type=kind, title="Leave approved", body="Secret reason", reference_id=ref)
        self.db.commit()
        return ref

    def rows(self, user_id: int) -> list[NotificationDelivery]:
        self.db.expire_all()
        return (self.db.query(NotificationDelivery).join(Notification, Notification.id == NotificationDelivery.notification_id)
                .filter(Notification.user_id == user_id).order_by(NotificationDelivery.id).all())

    def row(self, user_id: int) -> NotificationDelivery:
        (only,) = self.rows(user_id)
        return only

    def state(self, user_id: int) -> tuple[str, str | None]:
        row = self.row(user_id)
        return row.status, row.error_code

    def token(self, user_id: int) -> DeviceToken:
        self.db.expire_all()
        return self.db.query(DeviceToken).filter(DeviceToken.user_id == user_id).one()

    def run(self, **later: float) -> dict[str, int]:
        # never behind the real clock, which dates the notifications (creating many can take a while)
        self.now = max(self.now + timedelta(**later), datetime.utcnow() + timedelta(milliseconds=5))
        return self.worker.run_once()


@pytest.fixture
def world(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    expo = Expo()
    monkeypatch.setattr(push, "_client", lambda: httpx.Client(transport=httpx.MockTransport(expo)))
    db_session.query(NotificationDelivery).delete()
    db_session.commit()
    w = World(db_session, expo)
    w.switch("ON")
    yield w
    db_session.rollback()
    db_session.query(NotificationDelivery).delete()
    db_session.query(AppSetting).filter(AppSetting.key == push.SETTING_KEY).delete()
    db_session.query(User).filter(User.id.in_(w.people)).update({"is_active": False}, synchronize_session=False)
    db_session.commit()


# ------------------------------------------------------------------ push OFF
@pytest.mark.parametrize("value", [None, "OFF", "", "false", "0"])
def test_off_is_the_default_and_nothing_is_ever_sent_or_kept_for_later(world: World, value: str | None) -> None:
    if value is None:
        world.db.query(AppSetting).filter(AppSetting.key == push.SETTING_KEY).delete()
        world.db.commit()
    else:
        world.switch(value)
    u = world.person()
    ref = world.tell(u)
    assert world.state(u) == ("SKIPPED", "PUSH_OFF")
    assert world.db.query(Notification).filter(Notification.reference_id == ref).count() == 1  # still in the inbox
    world.run()
    world.switch("ON")
    world.run(minutes=1)
    assert world.expo.calls == 0 and world.state(u) == ("SKIPPED", "PUSH_OFF")


def test_switching_off_cancels_what_is_waiting_and_retrying(world: World) -> None:
    waiting, retrying = world.person(), world.person()
    world.tell(retrying)
    world.expo.before = lambda: httpx.Response(503)
    world.run()
    world.tell(waiting)
    world.switch("OFF")
    calls = world.expo.calls
    assert world.run(minutes=5)["push_off"] == 2
    world.switch("ON")
    world.run(minutes=5)
    assert world.expo.calls == calls
    assert world.state(waiting) == world.state(retrying) == ("SKIPPED", "PUSH_OFF")


def test_off_and_on_again_while_the_worker_was_down_releases_nothing_old(world: World) -> None:
    old, new = world.person(), world.person()
    world.tell(old)
    world.switch("OFF")
    world.switch("ON")
    world.tell(new)
    world.run()
    assert world.state(old) == ("SKIPPED", "PUSH_OFF") and world.expo.sent_to == [world.token(new).token]


def test_switching_off_in_the_middle_of_a_run_stops_before_the_request(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()
    world.tell(u)
    find = world.worker._tokens
    monkeypatch.setattr(world.worker, "_tokens", lambda *a: (find(*a), world.switch("OFF"))[0])
    world.run()
    assert world.expo.calls == 0 and world.state(u) == ("SKIPPED", "PUSH_OFF") and world.row(u).attempts == 0


def test_receipts_are_not_fetched_while_off(world: World) -> None:
    u = world.person()
    world.tell(u)
    world.run()
    world.switch("OFF")
    world.run(minutes=20)
    assert world.expo.receipt_requests == [] and world.state(u) == ("SENT", None)


# ------------------------------------------------------------------ what gets into the outbox
def test_only_what_the_policy_allows_is_put_in_the_outbox_and_only_once(world: World) -> None:
    u = world.person()
    world.tell(u, ref="customer:DOCTOR:5:ASSIGNED:900001", kind="CUSTOMER")
    world.tell(u, ref="task:900001:APPROVED:1", kind="TASK")
    assert world.rows(u) == []
    ref = world.tell(u)
    world.tell(u, ref=ref)
    assert world.row(u).status == "PENDING"


def test_only_an_important_admin_announcement_is_pushed(world: World) -> None:
    u = world.person()
    admin = world.db.query(User).join(Role, Role.id == User.role_id).filter(Role.code == "ADMIN", User.is_active == True).first()
    for important in (False, True):
        request = BroadcastCreate(client_uuid=uuid.uuid4(), audience_type="USERS", user_ids=[u], title="Secret title",
                                  body="Secret body", is_important=important)
        for _ in range(2):  # the sender's app repeats the request
            BroadcastService(world.db).send(admin, request)
        assert len(world.rows(u)) == int(important)
    world.run()
    ((message,),) = world.expo.sends
    assert (message["title"], message["body"]) == ("New announcement", "Open MEDIATE360 to read it.")


def test_an_outbox_failure_keeps_the_notification(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()

    def broken(_db: Session) -> None:
        raise RuntimeError("no settings")

    monkeypatch.setattr(push, "push_on_since", broken)
    ref = world.tell(u)
    assert world.db.query(Notification).filter(Notification.reference_id == ref).count() == 1 and world.rows(u) == []


def test_a_rolled_back_operation_leaves_no_push(world: World) -> None:
    u = world.person()
    world.db.get(User, u).phone = "9300000000"  # the operation itself
    NotificationService(world.db).notify([u], notification_type="LEAVE", title="t", body="b", reference_id="leave:900000:APPROVED")
    world.db.rollback()
    assert world.rows(u) == []


# ------------------------------------------------------------------ sending
def test_sent_once_with_generic_text_then_confirmed(world: World) -> None:
    u = world.person()
    ref = world.tell(u)
    assert world.run()["sent"] == 1
    nid = world.db.query(Notification.id).filter(Notification.reference_id == ref).scalar()
    ((message,),) = world.expo.sends
    assert 21_500 < message.pop("ttl") <= 21_600
    assert message == {"to": world.token(u).token, "title": "Leave update", "body": "Open MEDIATE360 to view.",
                       "sound": "default", "priority": "high", "data": {"nid": nid, "type": "LEAVE"}}
    row = world.row(u)
    assert (row.status, row.attempts, row.device_token_id) == ("SENT", 1, world.token(u).id) and row.expo_ticket_id
    world.expo.receipts[row.expo_ticket_id] = {"status": "ok"}
    world.run(minutes=14)
    assert world.expo.receipt_requests == []  # too early to ask
    assert world.run(minutes=2)["delivered"] == 1
    world.run(hours=1)
    assert world.state(u) == ("DELIVERED", None) and world.expo.calls == 2


def test_large_queue_goes_out_in_requests_of_at_most_100(world: World) -> None:
    u = world.person()
    for _ in range(230):
        world.tell(u)
    assert world.run()["sent"] == 230
    assert [len(r) for r in world.expo.sends] == [100, 100, 30]
    assert len({m["data"]["nid"] for r in world.expo.sends for m in r}) == 230


def test_newest_phone_is_used(world: World) -> None:
    u = world.person()
    first = world.token(u)
    world.db.add(DeviceToken(user_id=u, token="ExponentPushToken[newest]", platform="ANDROID", session_id=first.session_id,
                             updated_at=first.updated_at + timedelta(minutes=1)))
    world.db.commit()
    world.tell(u)
    world.run()
    assert world.expo.sent_to == ["ExponentPushToken[newest]"]


@pytest.mark.parametrize("change", ["logout", "revoked", "expired", "no_session", "other_users_session", "inactive", "deleted"])
def test_nothing_goes_to_a_phone_that_is_no_longer_signed_in(world: World, change: str) -> None:
    u, other = world.person(), world.person()
    world.tell(u)
    token, user = world.token(u), world.db.get(User, u)
    session = world.db.query(RefreshToken).filter(RefreshToken.user_id == u).one()
    if change == "logout":
        token.is_active = False
    elif change == "revoked":
        session.is_revoked = True
    elif change == "expired":
        session.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    elif change == "no_session":
        token.session_id = None
    elif change == "other_users_session":
        token.session_id = world.token(other).session_id
    elif change == "inactive":
        user.is_active = False
    else:
        user.is_deleted = True
    world.db.commit()
    world.run()
    reason = "USER_INACTIVE" if change in ("inactive", "deleted") else "NO_DEVICE"
    assert world.expo.calls == 0 and world.state(u) == ("SKIPPED", reason)


def test_a_refreshed_login_keeps_receiving(world: World) -> None:
    u = world.person()
    old = world.db.query(RefreshToken).filter(RefreshToken.user_id == u).one()
    old.is_revoked = True
    world.db.flush()
    world.db.add(RefreshToken(user_id=u, token_hash=uuid.uuid4().hex, family_id=old.family_id, device_id=old.device_id,
                              is_revoked=False, expires_at=old.expires_at))
    world.db.commit()
    world.tell(u)
    assert world.run()["sent"] == 1


# ------------------------------------------------------------------ retries and age
def _http(status: int) -> Callable[[], httpx.Response]:
    return lambda: httpx.Response(status, text="busy")


def _no_connection() -> httpx.Response:
    raise httpx.ConnectError("no route")


@pytest.mark.parametrize("failure", [_http(429), _http(503), _http(401), _no_connection, "MessageRateExceeded"])
def test_retries_after_1_5_15_60_180_minutes_then_gives_up(world: World, failure) -> None:
    u = world.person()
    world.tell(u)
    if isinstance(failure, str):
        world.expo.ticket = lambda _m: error(failure)
    else:
        world.expo.before = failure
    world.run()
    for done, wait in enumerate((1, 5, 15, 60, 180), start=1):
        assert (world.row(u).status, world.row(u).attempts, len(world.expo.sends)) == ("PENDING", done, done)
        world.run(minutes=wait, seconds=-2)
        assert len(world.expo.sends) == done, "sent too early"
        world.run(seconds=2)
        assert len(world.expo.sends) == done + 1
    row = world.row(u)
    assert (row.status, row.attempts) == ("FAILED", 6) and row.error_code
    world.run(minutes=60)
    assert len(world.expo.sends) == 6


def test_a_retry_that_works_is_the_last_one(world: World) -> None:
    u = world.person()
    world.tell(u)
    world.expo.before = _http(503)
    world.run()
    world.expo.before = lambda: None
    assert world.run(minutes=1)["sent"] == 1
    world.run(hours=2)
    row = world.row(u)
    assert (row.status, row.attempts, row.error_code, len(world.expo.sends)) == ("SENT", 2, None, 2)


def test_nothing_older_than_six_hours_is_sent(world: World) -> None:
    waiting, tried = world.person(), world.person()
    world.tell(tried)
    world.expo.before = _http(503)
    world.run()
    world.tell(waiting)
    calls = world.expo.calls
    assert world.run(hours=6, minutes=1)["expired"] == 2  # the worker was down meanwhile
    assert world.expo.calls == calls
    assert world.state(waiting) == ("SKIPPED", "EXPIRED") and world.state(tried) == ("FAILED", "EXPIRED")


def test_a_late_message_may_not_be_shown_after_six_hours(world: World) -> None:
    world.tell(world.person())
    world.run(hours=5, minutes=30)
    assert 1_700 < world.expo.sends[0][0]["ttl"] <= 1_800


# ------------------------------------------------------------------ invalid tokens
def test_invalid_token_is_switched_off_and_does_not_affect_others(world: World) -> None:
    gone, fine = world.person(), world.person()
    world.tell(gone, fine)
    dead = world.token(gone).token
    world.expo.ticket = lambda m: error("DeviceNotRegistered", f'"{dead}" is not registered') if m["to"] == dead else ok(m)
    world.run()
    row, token = world.row(gone), world.token(gone)
    assert (row.status, row.error_code, row.error_message) == ("FAILED", "DeviceNotRegistered", '"[token]" is not registered')
    assert (token.is_active, token.deactivated_reason) == (False, "EXPO_INVALID") and token.deactivated_at
    assert world.state(fine) == ("SENT", None) and world.token(fine).is_active
    world.tell(gone)
    world.run(minutes=10)
    assert world.expo.sent_to.count(dead) == 1 and world.rows(gone)[-1].error_code == "NO_DEVICE"


def test_invalid_token_reported_only_in_the_receipt(world: World) -> None:
    u = world.person()
    world.tell(u)
    world.run()
    world.expo.receipts[world.row(u).expo_ticket_id] = error("DeviceNotRegistered", f"{world.token(u).token} gone")
    world.run(minutes=16)
    assert world.state(u) == ("FAILED", "DeviceNotRegistered") and world.row(u).error_message == "[token] gone"
    assert world.token(u).deactivated_reason == "EXPO_INVALID" and len(world.expo.sends) == 1


def test_a_token_registered_again_since_the_push_stays_on(world: World) -> None:
    u = world.person()
    world.tell(u)
    world.run()
    world.expo.receipts[world.row(u).expo_ticket_id] = error("DeviceNotRegistered")
    world.token(u).updated_at = world.now + timedelta(minutes=5)
    world.db.commit()
    world.run(minutes=16)
    assert world.state(u)[0] == "FAILED" and world.token(u).is_active


@pytest.mark.parametrize("bad", ["fcm-raw-token", "ExponentPushToken[", "ExponentPushToken[]", "xExponentPushToken[a]"])
def test_text_that_is_not_an_expo_token_is_never_sent(world: World, bad: str) -> None:
    bad = f"{bad}{uuid.uuid4().hex}" if not bad.endswith("]") else bad
    u = world.person(token=bad)
    world.tell(u)
    world.run()
    assert world.expo.calls == 0 and world.state(u) == ("SKIPPED", "NO_DEVICE")
    assert world.token(u).deactivated_reason == "EXPO_INVALID"
    world.db.delete(world.token(u))
    world.db.commit()


def test_other_receipt_errors_and_missing_receipts(world: World) -> None:
    refused, silent = world.person(), world.person()
    world.tell(refused, silent)
    world.run()
    world.expo.receipts[world.row(refused).expo_ticket_id] = error("InvalidCredentials")
    world.run(minutes=16)
    assert world.state(refused) == ("FAILED", "InvalidCredentials") and world.token(refused).is_active
    world.run(minutes=1)
    assert len(world.expo.receipt_requests) == 1  # not asked again at once ...
    world.run(minutes=15)
    assert world.expo.receipt_requests[1:] == [[world.row(silent).expo_ticket_id]]  # ... but later
    world.run(hours=24)
    assert len(world.expo.receipt_requests) == 2 and world.state(silent) == ("SENT", None)


# ------------------------------------------------------------------ crashes
class Killed(BaseException):
    """The process dies: no handler of the worker may run any more."""


def _die(*_args, **_kwargs):
    raise Killed


def _stays_untouched_until_stale(world: World, u: int) -> None:
    assert world.row(u).status == "SENDING"
    world.worker = world.new_worker()  # the restarted server
    world.run(minutes=4)
    assert world.row(u).status == "SENDING"  # its owner might still be alive


def test_crash_before_the_request_is_sent_after_the_restart(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()
    world.tell(u)
    monkeypatch.setattr(world.worker, "_tokens", _die)
    with pytest.raises(Killed):
        world.run()
    _stays_untouched_until_stale(world, u)
    done = world.run(minutes=2)
    assert (done["recovered"], done["sent"]) == (1, 1) and world.row(u).status == "SENT"
    assert len(world.expo.sends) == 1 and world.row(u).attempts == 1


@pytest.mark.parametrize("moment", ["during the request", "before saving the answer"])
def test_crash_after_the_request_started_never_sends_twice(world: World, monkeypatch: pytest.MonkeyPatch, moment: str) -> None:
    u = world.person()
    world.tell(u)
    if moment == "during the request":
        world.expo.before = _die
    else:
        monkeypatch.setattr(world.worker, "_after", _die)
    with pytest.raises(Killed):
        world.run()
    world.expo.before = lambda: None
    _stays_untouched_until_stale(world, u)
    assert world.run(minutes=2)["unknown"] == 1
    world.run(hours=1)
    assert len(world.expo.sends) == 1 and world.state(u) == ("FAILED", "OUTCOME_UNKNOWN")


def test_crash_during_a_retry_is_recovered_too(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()
    world.tell(u)
    world.expo.before = _http(503)
    world.run()
    monkeypatch.setattr(world.worker, "_tokens", _die)
    with pytest.raises(Killed):
        world.run(minutes=1)
    world.expo.before = lambda: None
    _stays_untouched_until_stale(world, u)
    world.run(minutes=2)
    assert (world.row(u).status, world.row(u).attempts) == ("SENT", 2)


def test_crashed_rows_are_not_sent_once_push_is_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()
    world.tell(u)
    monkeypatch.setattr(world.worker, "_tokens", _die)
    with pytest.raises(Killed):
        world.run()
    world.switch("OFF")
    world.worker = world.new_worker()
    world.run(minutes=6)
    assert world.expo.calls == 0 and world.state(u) == ("SKIPPED", "PUSH_OFF")


def test_a_database_conflict_while_saving_the_answer_neither_loses_it_nor_sends_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    fine, gone = world.person(), world.person()
    world.tell(fine, gone)
    dead, after, conflicts = world.token(gone).token, world.worker._after, [1, 2]
    world.expo.ticket = lambda m: error("DeviceNotRegistered") if m["to"] == dead else ok(m)

    def conflict(*args):
        if conflicts and args[0].kind == push.INVALID_TOKEN:  # after the first row was changed
            conflicts.pop()
            raise OperationalError("UPDATE", {}, Exception("deadlock victim"))
        return after(*args)

    monkeypatch.setattr(world.worker, "_after", conflict)
    done = world.run()
    assert not conflicts and (done["sent"], done["failed"], done["invalid_tokens"]) == (1, 1, 1)
    assert world.state(fine) == ("SENT", None) and not world.token(gone).is_active and len(world.expo.sends) == 1


# ------------------------------------------------------------------ several workers
def test_a_second_worker_does_not_take_rows_being_sent(world: World) -> None:
    u = world.person()
    world.tell(u)
    second: list[dict] = []
    world.expo.before = lambda: second.append(world.new_worker().run_once()) if not second else None
    world.run()
    assert len(world.expo.sends) == 1 and not any(second[0].values()) and world.row(u).status == "SENT"


def test_a_worker_that_lost_its_claim_neither_sends_nor_overwrites(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    u = world.person()
    world.tell(u)
    slow, find = world.worker, world.worker._tokens

    def paused(*args):
        found = find(*args)
        monkeypatch.setattr(slow, "_tokens", find)
        world.now += timedelta(minutes=6)  # the computer slept; another worker takes over and finishes
        assert world.new_worker().run_once()["sent"] == 1
        return found

    monkeypatch.setattr(slow, "_tokens", paused)
    slow.run_once()
    assert len(world.expo.sends) == 1 and (world.row(u).status, world.row(u).attempts) == ("SENT", 1)


# ------------------------------------------------------------------ Expo's answers
def test_no_answer_in_time_is_not_sent_again(world: World) -> None:
    u = world.person()
    world.tell(u)

    def silence():
        raise httpx.ReadTimeout("no answer")

    world.expo.before = silence
    world.run()
    world.expo.before = lambda: None
    world.run(hours=1)
    assert len(world.expo.sends) == 1 and world.state(u) == ("FAILED", "OUTCOME_UNKNOWN")


@pytest.mark.parametrize("body", ["<html>", "[]", "{}", '{"data": []}', '{"data": {}}', '{"data": ["x"]}', '{"data": [{"status": "?"}]}'])
def test_an_answer_that_cannot_be_read_is_not_sent_again(world: World, body: str) -> None:
    u = world.person()
    world.tell(u)
    world.expo.before = lambda: httpx.Response(200, text=body)
    world.run()
    world.run(hours=1)
    assert len(world.expo.sends) == 1 and world.state(u) == ("FAILED", "OUTCOME_UNKNOWN")


def test_one_refused_message_does_not_hold_back_the_others(world: World) -> None:
    people = [world.person() for _ in range(5)]
    world.tell(*people)
    bad = world.token(people[2]).token
    world.expo.before = lambda: httpx.Response(400, json={"errors": []}) if bad in [m["to"] for m in world.expo.sends[-1]] else None
    done = world.run()
    assert (done["sent"], done["retry"]) == (4, 1) and world.state(people[2]) == ("PENDING", "HTTP_400")


def test_a_message_expo_will_never_accept_is_not_repeated(world: World) -> None:
    u = world.person()
    world.tell(u)
    world.expo.ticket = lambda _m: error("MessageTooBig")
    world.run()
    world.run(hours=1)
    assert len(world.expo.sends) == 1 and world.state(u) == ("FAILED", "MessageTooBig")


# ------------------------------------------------------------------ switches and logs
def test_the_worker_has_its_own_switch_and_starts_no_reminders(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []

    class Recorder:
        def __init__(self, **_kwargs) -> None:
            self.jobs: list[str] = []

        def add_job(self, *_args, id: str, **_kwargs) -> None:
            self.jobs.append(id)

        def start(self) -> None:
            started.append(self.jobs)

        def shutdown(self, wait: bool = True) -> None:
            pass

    for module in (worker, reminder_scheduler):
        monkeypatch.setattr(module, "BackgroundScheduler", Recorder)

    def server_start(**switches: bool) -> list[list[str]]:
        started.clear()
        for name, value in {"PUSH_WORKER_ENABLED": False, "SCHEDULER_ENABLED": False, **switches}.items():
            monkeypatch.setattr(get_settings(), name, value)
        with TestClient(app):
            return list(started)

    assert Settings.model_fields["PUSH_WORKER_ENABLED"].default is False
    assert server_start() == []
    assert server_start(PUSH_WORKER_ENABLED=True) == [["push_delivery"]]
    assert server_start(SCHEDULER_ENABLED=True) == [["attendance_reminders"]]


def test_production_does_not_switch_the_worker_on_by_itself() -> None:
    settings = Settings(_env_file=None, ENVIRONMENT="staging", SECRET_KEY="k" * 40, DEBUG=False, ALLOWED_ORIGINS=["https://x.test"],
                        DATABASE_URL="sqlite:///x.db", RATE_LIMIT_ENABLED=True, PUSH_WORKER_ENABLED=Settings.model_fields["PUSH_WORKER_ENABLED"].default)
    assert settings.PUSH_WORKER_ENABLED is False


def test_the_worker_adds_no_notifications(world: World) -> None:
    world.tell(world.person())
    before = world.db.query(Notification).count()
    world.run()
    assert world.db.query(Notification).count() == before


def test_a_failed_run_is_logged_and_no_token_reaches_the_log(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    u = world.person()
    token = world.token(u).token
    world.tell(u)
    world.expo.ticket = lambda _m: error(f"Bad {token}", f"{token} refused")
    worker.tick(world.worker)
    assert world.row(u).error_code == "Bad [token]" and world.row(u).error_message == "[token] refused"

    class DriverError(Exception):
        orig = f"violation: {token}"

    def broken():
        raise DriverError(token)

    monkeypatch.setattr(world.worker, "run_once", broken)
    worker.tick(world.worker)
    assert "push delivery run failed: DriverError: violation: [token]" in caplog.text
    assert "'retry': 1" in caplog.text and token not in caplog.text


def test_no_request_path_talks_to_expo() -> None:
    """Only the worker may import the sender."""
    import pathlib

    users = {p.name for p in pathlib.Path("app").rglob("*.py")
             if any(s in p.read_text(encoding="utf-8") for s in ("send_messages(", "fetch_receipts(", "exp.host"))}
    assert users == {"push.py", "delivery.py"} and delivery.RETRY_MINUTES == (1, 5, 15, 60, 180)
