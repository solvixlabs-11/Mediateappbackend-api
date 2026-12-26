"""Notification core: recipients of every event, exactly-once delivery, failure isolation, Hindi, announcements.

The chart used throughout (names of the fixture keys):

    top (Manager) > mid (Manager) > low (Manager) > mr      and   mid > mr_mid
    other_top (Manager) > other (Manager) > other_mr        an unrelated team
"""

from __future__ import annotations

import itertools
import re
import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.visibility import manager_chain_ids, team_subtree_ids
from app.modules.attendance.models import Attendance
from app.modules.customers.models import Doctor
from app.modules.dcr.models import DcrVisit
from app.modules.notifications import catalog, events, recipients
from app.modules.notifications import service as service_module
from app.modules.notifications.models import DeviceToken, Notification, NotificationBroadcast
from app.modules.notifications.service import NotificationService
from app.modules.notifications.text import TITLE_COLUMN, clean_text, fit_title, utf16_units
from app.modules.security.events import SecurityEventService
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User
from tests.auth_helpers import sign_in

API = "/api/v1"
_n = itertools.count(1)
HINDI = "कल सुबह 10 बजे बैठक है। कृपया समय पर आएँ।"


class Org:
    def __init__(self, db: Session, client: TestClient) -> None:
        self.db, self.client = db, client
        self.users: dict[str, User] = {}
        self._headers: dict[str, dict[str, str]] = {}

    def add(self, key: str, role: str, manager: str | None = None) -> User:
        n = next(_n)
        r = self.db.query(Role).filter(Role.code == role).one()
        u = User(email=f"nc{n}.{key}@test.local", full_name=f"NC{n} {key.title()}", phone=f"94{n:08d}", role_id=r.id,
                 hashed_password="x", is_active=True,
                 registration_code=f"MED{95000 + n}")  # a range no other test file uses
        self.db.add(u)
        self.db.flush()
        self.db.add(EmployeeProfile(user_id=u.id))
        if manager:
            self.db.add(ManagerMRAssignment(manager_id=self.id(manager), mr_id=u.id))
        self.db.commit()
        self.users[key] = u
        return u

    def id(self, key: str) -> int:
        return self.users[key].id

    def ids(self, *keys: str) -> set[int]:
        return {self.id(k) for k in keys}

    def h(self, key: str) -> dict[str, str]:
        if key not in self._headers:
            res = sign_in(self.client, self.users[key].email)
            assert res.status_code == 200, res.text
            self._headers[key] = {"Authorization": f"Bearer {res.json()['access_token']}"}
        return self._headers[key]

    def told(self, reference_like: str) -> dict[int, Notification]:
        """user id -> notification, for one event reference (SQL LIKE pattern)."""
        self.db.expire_all()
        rows = self.db.query(Notification).filter(Notification.reference_id.like(reference_like)).all()
        assert len({(r.user_id, r.reference_id) for r in rows}) == len(rows), "someone was told twice"
        return {r.user_id: r for r in rows}

    def other_admins(self, *but: str) -> set[int]:
        return set(recipients.admin_ids(self.db)) - self.ids(*but)


@pytest.fixture
def org(db_session: Session, client: TestClient):
    o = Org(db_session, client)
    o.add("admin", "ADMIN")
    o.add("admin2", "ADMIN")
    o.add("top", "MANAGER")
    o.add("mid", "MANAGER", "top")
    o.add("low", "MANAGER", "mid")
    o.add("mr", "MR", "low")
    o.add("mr_mid", "MR", "mid")
    o.add("other_top", "MANAGER")
    o.add("other", "MANAGER", "other_top")
    o.add("other_mr", "MR", "other")
    yield o
    # keep the shared test database free of extra active people (other tests count Admins and team members)
    db_session.rollback()
    ids = [u.id for u in o.users.values()]
    db_session.query(ManagerMRAssignment).filter(ManagerMRAssignment.mr_id.in_(ids)).update(
        {"is_active": False, "unassigned_at": datetime.utcnow()}, synchronize_session=False)
    db_session.query(User).filter(User.id.in_(ids)).update({"is_active": False}, synchronize_session=False)
    db_session.commit()


# ------------------------------------------------------------------ reporting chain
def test_chain_is_complete_nearest_first_and_the_reverse_of_the_subtree(org: Org) -> None:
    db = org.db
    assert manager_chain_ids(db, org.id("mr")) == [org.id("low"), org.id("mid"), org.id("top")]
    assert manager_chain_ids(db, org.id("low")) == [org.id("mid"), org.id("top")]
    assert manager_chain_ids(db, org.id("top")) == []
    for above, person in itertools.product(org.users, repeat=2):
        up = org.id(above) in manager_chain_ids(db, org.id(person))
        down = org.id(person) in team_subtree_ids(db, org.id(above))
        assert up == down, (above, person)


def test_chain_survives_a_loop_a_closed_link_and_an_inactive_manager(org: Org) -> None:
    db = org.db
    db.add(ManagerMRAssignment(manager_id=org.id("mr_mid"), mr_id=org.id("top")))  # top reports to its own MR
    db.flush()
    assert set(manager_chain_ids(db, org.id("mr_mid"))) == org.ids("mid", "top")
    assert set(manager_chain_ids(db, org.id("mr"))) == org.ids("low", "mid", "top", "mr_mid")
    db.rollback()

    org.users["mid"].is_active = False  # the level above an inactive Manager is still told, the Manager is not
    db.commit()
    who = recipients.customer_audience(db, assignee_id=org.id("mr"), previous_id=None, actor_id=None)
    assert set(recipients.active_only(db, who.managers)) == org.ids("low", "top")

    link = db.query(ManagerMRAssignment).filter_by(manager_id=org.id("low"), mr_id=org.id("mr")).one()
    link.is_active, link.unassigned_at = False, datetime.utcnow()
    db.flush()
    assert manager_chain_ids(db, org.id("mr")) == []


# ------------------------------------------------------------------ customers
KINDS = {"DOCTOR": ("doctors", "full_name"), "CHEMIST": ("chemists", "shop_name"), "STOCKIST": ("stockists", "agency_name")}


def _create(org: Org, by: str, kind: str = "DOCTOR") -> tuple[int, str]:
    path, name_field = KINDS[kind]
    name = f"Asha {uuid.uuid4().hex[:6]}"
    body = {name_field: name, "contact_person": "Ravi", "specialization": "Cardiology", "phone": "9876543210"}
    res = org.client.post(f"{API}/customers/{path}", headers=org.h(by), json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"], name


def _assign(org: Org, cid: int, to: str, kind: str = "DOCTOR") -> int:
    res = org.client.post(f"{API}/customers/assignments", headers=org.h("admin"),
                          json={"customer_type": kind, "customer_id": cid, "employee_id": org.id(to)})
    assert res.status_code == 201, res.text
    return res.json()["id"]


@pytest.mark.parametrize("kind", list(KINDS))
def test_customer_created_by_mr_reaches_the_whole_chain_and_admins_only(org: Org, kind: str) -> None:
    cid, name = _create(org, "mr", kind)
    told = org.told(f"customer:{kind}:{cid}:CREATED")
    assert set(told) == org.ids("low", "mid", "top") | org.other_admins()
    note = told[org.id("top")]
    assert name in note.body and org.users["mr"].full_name in note.body
    assert note.notification_type == "CUSTOMER" and note.dedupe_key == f"CUSTOMER|customer:{kind}:{cid}:CREATED"


def test_customer_created_by_manager_tells_the_levels_above_not_their_mrs(org: Org) -> None:
    cid, _ = _create(org, "mid")
    assert set(org.told(f"customer:DOCTOR:{cid}:%")) == org.ids("top") | org.other_admins()


def test_customer_created_by_admin_tells_only_the_other_admins(org: Org) -> None:
    cid, _ = _create(org, "admin")
    told = org.told(f"customer:DOCTOR:{cid}:%")
    assert set(told) == org.other_admins("admin")
    assert "not assigned to anyone yet" in told[org.id("admin2")].body


def test_first_assignment_to_an_mr_and_to_a_manager(org: Org) -> None:
    cid, name = _create(org, "admin")
    a = _assign(org, cid, "mr")
    told = org.told(f"customer:DOCTOR:{cid}:ASSIGNED:{a}")
    assert set(told) == org.ids("mr", "low", "mid", "top") | org.other_admins("admin")
    assert told[org.id("mr")].title == "Doctor assigned to you" and name in told[org.id("mr")].body
    assert org.users["mr"].full_name in told[org.id("top")].body

    cid, _ = _create(org, "admin")
    a = _assign(org, cid, "low")
    assert set(org.told(f"customer:DOCTOR:{cid}:ASSIGNED:{a}")) == org.ids("low", "mid", "top") | org.other_admins("admin")


def test_reassignment_to_another_team_never_names_the_new_assignee_to_the_old_side(org: Org) -> None:
    cid, name = _create(org, "admin")
    first = _assign(org, cid, "mr")
    second = _assign(org, cid, "other_mr")
    old_side = org.told(f"customer:DOCTOR:{cid}:UNASSIGNED:{first}")
    new_side = org.told(f"customer:DOCTOR:{cid}:ASSIGNED:{second}")
    assert set(old_side) == org.ids("mr", "low", "mid", "top")
    assert set(new_side) == org.ids("other_mr", "other", "other_top") | org.other_admins("admin")
    new_name, old_name = org.users["other_mr"].full_name, org.users["mr"].full_name
    for n in old_side.values():
        assert name in n.body and new_name not in n.title + n.body
        assert catalog.target_for(n.reference_id) is None  # no link either: it could reveal the new assignee
    for key in ("other_mr", "other", "other_top"):  # and the new team is not told who had it before
        assert old_name not in new_side[org.id(key)].body
    assert old_name in new_side[org.id("admin2")].body and new_name in new_side[org.id("admin2")].body


def test_reassignment_inside_one_team_tells_shared_managers_once(org: Org) -> None:
    cid, _ = _create(org, "admin")
    first = _assign(org, cid, "mr")
    second = _assign(org, cid, "mr_mid")
    old_side = org.told(f"customer:DOCTOR:{cid}:UNASSIGNED:{first}")
    new_side = org.told(f"customer:DOCTOR:{cid}:ASSIGNED:{second}")
    assert set(old_side) == org.ids("mr", "low")  # low manages only the previous assignee
    assert set(new_side) == org.ids("mr_mid", "mid", "top") | org.other_admins("admin")
    assert "moved from" in new_side[org.id("mid")].body


def test_reassignment_from_a_manager_to_their_own_mr(org: Org) -> None:
    cid, _ = _create(org, "admin")
    first = _assign(org, cid, "low")
    second = _assign(org, cid, "mr")
    old_side = org.told(f"customer:DOCTOR:{cid}:UNASSIGNED:{first}")
    assert set(old_side) == org.ids("low") and org.users["mr"].full_name not in old_side[org.id("low")].body
    assert set(org.told(f"customer:DOCTOR:{cid}:ASSIGNED:{second}")) == org.ids("mr", "mid", "top") | org.other_admins("admin")


def test_closing_an_assignment(org: Org) -> None:
    cid, _ = _create(org, "admin", "CHEMIST")
    a = _assign(org, cid, "mr", "CHEMIST")
    res = org.client.post(f"{API}/customers/assignments/{a}/close", headers=org.h("admin"), json={})
    assert res.status_code == 200, res.text
    told = org.told(f"customer:CHEMIST:{cid}:UNASSIGNED:{a}")
    assert set(told) == org.ids("mr", "low", "mid", "top") | org.other_admins("admin")
    assert told[org.id("mr")].title == "Chemist no longer assigned to you"


def test_import_is_one_summary_to_every_admin(org: Org) -> None:
    before = org.db.query(Notification).count()
    res = org.client.post(f"{API}/customers/import", headers=org.h("admin"), json={
        "entity_type": "CHEMIST", "csv_content": "shop_name,phone\nAlpha Medical,9000000001\nBeta Medical,9000000002\n,1\n"})
    if res.status_code == 422:  # the endpoint takes a file upload
        res = org.client.post(f"{API}/customers/import?entity_type=CHEMIST", headers=org.h("admin"),
                              files={"file": ("c.csv", b"shop_name,phone\nAlpha Medical,9000000001\nBeta Medical,9000000002\n,1\n")})
    assert res.status_code == 200, res.text
    assert org.db.query(Notification).count() - before == len(org.other_admins())
    note = org.db.query(Notification).filter(Notification.user_id == org.id("admin")).order_by(Notification.id.desc()).first()
    assert "imported 2 chemist(s)" in note.body and "1 row(s) could not" in note.body


def test_import_that_created_nothing_is_not_announced(org: Org) -> None:
    before = org.db.query(Notification).count()
    events.customers_imported(org.db, "STOCKIST", 5, 0, org.users["admin"])  # the import counts these but creates none
    events.customers_imported(org.db, "DOCTOR", 0, 3, org.users["admin"])
    assert org.db.query(Notification).count() == before


# ------------------------------------------------------------------ meetings, reviews, tasks
def _meeting(org: Org, by: str, status: str = "APPLIED", organiser: str | None = None) -> int:
    res = org.client.post(f"{API}/meetings", headers=org.h(by), json={
        "agenda": "Quarterly review", "meeting_type": "CYCLE_MEETING", "start_date": "2027-01-05T10:00:00",
        "end_date": "2027-01-05T11:00:00", "status": status, "organiser_id": org.id(organiser) if organiser else None})
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


def test_meeting_submitted_directly_or_from_a_draft_then_decided(org: Org) -> None:
    deciders = org.ids("mid") | org.other_admins()  # direct Manager only, not the whole chain
    assert set(org.told(f"meeting:{_meeting(org, 'low')}:SUBMITTED")) == deciders

    mid = _meeting(org, "low", "DRAFT", organiser="other")
    assert org.told(f"meeting:{mid}:%") == {}
    assert org.client.post(f"{API}/meetings/{mid}/submit", headers=org.h("low")).status_code == 200
    assert set(org.told(f"meeting:{mid}:SUBMITTED")) == deciders | org.ids("other")
    res = org.client.post(f"{API}/meetings/{mid}/reject", headers=org.h("mid"), params={"remarks": "Clash"})
    assert res.status_code == 200, res.text
    told = org.told(f"meeting:{mid}:REJECTED")
    assert set(told) == org.ids("low", "other") and "Remarks: Clash" in told[org.id("low")].body


@pytest.mark.parametrize("kind", ["ATTENDANCE", "VISIT"])
def test_record_review_tells_the_owner_and_an_admin_correction_is_told_again(org: Org, kind: str) -> None:
    day = date(2026, 11, 3)
    if kind == "ATTENDANCE":
        rec = Attendance(user_id=org.id("mr"), date=day, status="PRESENT", check_in_time=datetime(2026, 11, 3, 4))
    else:
        doc = org.db.query(Doctor).first() or Doctor(full_name="Visit Doc", code=f"T{next(_n)}")
        org.db.add(doc)
        org.db.flush()
        rec = DcrVisit(user_id=org.id("mr"), doctor_id=doc.id, customer_type="DOCTOR", dcr_date=day)
    org.db.add(rec)
    org.db.commit()
    url = f"{API}/approvals/reviews/{kind}/{rec.id}/decision"
    res = org.client.post(url, headers=org.h("low"), json={"decision": "REJECTED", "comments": "Wrong place"})
    assert res.status_code == 200, res.text
    told = org.told(f"review:{kind}:{rec.id}:REJECTED:%")
    assert set(told) == org.ids("mr")
    assert "03 Nov 2026" in told[org.id("mr")].body and "Wrong place" in told[org.id("mr")].body
    assert org.client.post(url, headers=org.h("admin"), json={"decision": "APPROVED"}).status_code == 200
    assert set(org.told(f"review:{kind}:{rec.id}:APPROVED:%")) == org.ids("mr")


def test_task_progress_tells_the_creator_once_a_day(org: Org) -> None:
    res = org.client.post(f"{API}/tasks", headers=org.h("low"), json={
        "title": "Collect feedback", "due_date": (date.today() + timedelta(days=5)).isoformat(), "assigned_to_id": org.id("mr")})
    assert res.status_code == 201, res.text
    tid = res.json()["tasks"][0]["id"]
    assert org.client.post(f"{API}/tasks/{tid}/start", headers=org.h("mr")).status_code == 200
    for note in ("Half done", "Almost done"):
        assert org.client.post(f"{API}/tasks/{tid}/progress", headers=org.h("mr"),
                               json={"note": note, "progress_percent": 50}).status_code == 200
    assert set(org.told(f"task:{tid}:PROGRESS:%")) == org.ids("low")


# ------------------------------------------------------------------ security alerts
def _raise(org: Org, event: str, risk: str, user: str | None = "mr") -> None:
    SecurityEventService.record(org.db, event, risk=risk, user_id=org.id(user) if user else None, description="t")


@pytest.mark.parametrize(("event", "risk", "alert"), [
    ("TOKEN_REUSE", "CRITICAL", True), ("LOGIN_BLOCKED_ACTIVE_DEVICE", "HIGH", True),
    ("DEVICE_REGISTERED", "MEDIUM", True), ("DEVICE_REGISTERED", "LOW", False),  # LOW: the account's first device
    ("MOCK_LOCATION", "HIGH", True), ("GPS_REJECTED", "MEDIUM", True),
    ("GPS_SUSPICIOUS", "HIGH", True), ("GPS_SUSPICIOUS", "CRITICAL", True), ("GPS_SUSPICIOUS", "MEDIUM", False),
    ("LOGIN_SUCCESS", "LOW", False), ("LOGIN_FAILED", "MEDIUM", False), ("DEVICE_CHANGED", "HIGH", False),
])
def test_security_events_that_alert_admins(org: Org, event: str, risk: str, alert: bool) -> None:
    _raise(org, event, risk)
    told = org.told(f"sec:{event}:{org.id('mr')}:%")
    assert set(told) == (org.other_admins() if alert else set())
    if alert:
        assert org.users["mr"].full_name in told[org.id("admin")].body


def test_one_security_alert_per_event_type_and_user_per_hour(org: Org, monkeypatch: pytest.MonkeyPatch) -> None:
    for _ in range(3):
        _raise(org, "MOCK_LOCATION", "HIGH")
    first = org.told(f"sec:MOCK_LOCATION:{org.id('mr')}:%")
    assert set(first) == org.other_admins()
    _raise(org, "GPS_REJECTED", "HIGH")  # another type
    _raise(org, "MOCK_LOCATION", "HIGH", "mr_mid")  # another user
    assert org.told(f"sec:GPS_REJECTED:{org.id('mr')}:%") and org.told(f"sec:MOCK_LOCATION:{org.id('mr_mid')}:%")

    # 50 minutes old but from the previous clock hour: still inside the 60 minutes. After 61 minutes: a new alert.
    def age(minutes: int) -> int:
        at = datetime.utcnow() - timedelta(minutes=minutes)
        ref = f"sec:MOCK_LOCATION:{org.id('mr')}:{at - timedelta(hours=1):%Y%m%d%H}"
        org.db.query(Notification).filter(Notification.reference_id.like(f"sec:MOCK_LOCATION:{org.id('mr')}:%")).update(
            {"created_at": at, "reference_id": ref, "dedupe_key": f"SECURITY|{ref}"}, synchronize_session=False)
        _raise(org, "MOCK_LOCATION", "HIGH")
        return org.db.query(Notification).filter(
            Notification.user_id == org.id("admin"), Notification.reference_id.like(f"sec:MOCK_LOCATION:{org.id('mr')}:%")).count()

    assert age(50) == 1
    assert age(61) == 2
    monkeypatch.setattr(get_settings(), "SECURITY_NOTIFY_ADMINS", False)
    _raise(org, "TOKEN_REUSE", "CRITICAL")
    assert org.told(f"sec:TOKEN_REUSE:{org.id('mr')}:%") == {}


def test_security_alert_without_a_known_user(org: Org) -> None:
    org.db.query(Notification).filter(Notification.reference_id.like("sec:TOKEN_REUSE:none:%")).delete()
    _raise(org, "TOKEN_REUSE", "CRITICAL", None)
    assert "an unknown user" in org.told("sec:TOKEN_REUSE:none:%")[org.id("admin")].body


# ------------------------------------------------------------------ exactly once
def _notify(org: Org, ref: str, *keys: str, **kw) -> list[int]:
    return NotificationService(org.db).notify(
        [org.id(k) for k in keys], notification_type="LEAVE", title="t", body="b", reference_id=ref, **kw)


def test_notify_skips_repeats_the_actor_and_inactive_people(org: Org) -> None:
    ref = f"leave:{next(_n) + 900000}:SUBMITTED"
    org.users["other"].is_active = False
    org.db.commit()
    assert set(_notify(org, ref, "low", "low", "mid", "mr", "other", actor_id=org.id("mr"))) == org.ids("low", "mid")
    assert _notify(org, ref, "low", "mid", "top") == [org.id("top")]


def test_a_row_from_before_dedupe_key_still_prevents_a_repeat(org: Org) -> None:
    ref = f"leave:{next(_n) + 900000}:SUBMITTED"
    org.db.add(Notification(user_id=org.id("low"), title="old", body="old", notification_type="LEAVE", reference_id=ref))
    org.db.commit()
    assert _notify(org, ref, "low", "mid") == [org.id("mid")]


def test_the_unique_index_decides_when_another_request_was_faster(org: Org, monkeypatch: pytest.MonkeyPatch) -> None:
    ref = f"leave:{next(_n) + 900000}:SUBMITTED"
    assert _notify(org, ref, "low") == [org.id("low")]
    real, calls = NotificationService._already_told, []

    def late(self, ids, kind, reference):  # the first look happens "before" the other request committed
        calls.append(ids)
        return set() if len(calls) == 1 else real(self, ids, kind, reference)

    monkeypatch.setattr(NotificationService, "_already_told", late)
    assert set(_notify(org, ref, "low", "mid", "top")) == org.ids("mid", "top")
    assert set(org.told(ref)) == org.ids("low", "mid", "top")


def test_removing_a_notification_does_not_let_the_event_come_back(org: Org) -> None:
    ref = f"leave:{next(_n) + 900000}:SUBMITTED"
    _notify(org, ref, "low")
    org.db.commit()
    nid = org.told(ref)[org.id("low")].id
    assert org.client.delete(f"{API}/notifications/{nid}", headers=org.h("low")).status_code == 204
    assert org.client.get(f"{API}/notifications/{nid}", headers=org.h("low")).status_code == 404
    assert nid not in [n["id"] for n in org.client.get(f"{API}/notifications", headers=org.h("low")).json()]
    assert org.db.get(Notification, nid) is not None  # the record is kept
    assert _notify(org, ref, "low") == []


# ------------------------------------------------------------------ a notification failure never fails the business
@pytest.mark.parametrize("broken", ["add_rows", "recipients"])
def test_business_operation_survives_a_notification_failure(org: Org, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("notification store down")

    if broken == "add_rows":
        monkeypatch.setattr(NotificationService, "add_rows", boom)
    else:
        monkeypatch.setattr(events, "customer_audience", boom)
    cid, name = _create(org, "mr")
    assert _assign(org, cid, "other_mr")
    org.db.expire_all()
    assert org.db.get(Doctor, cid).full_name == name
    assert org.told(f"customer:DOCTOR:{cid}:%") == {}


def test_failure_undoes_only_the_notification_part_and_logs_no_personal_text(
    org: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(service_module.logger, "error", lambda msg, *a: logged.append(msg % a))
    org.users["mr"].full_name = "Changed Name"
    with service_module.isolated(org.db, "test:ref"):
        org.db.add(Notification(user_id=org.id("low"), title="Secret Patient", body="Secret Patient",
                                notification_type="LEAVE", reference_id="x", dedupe_key="same"))
        org.db.flush()
        org.db.add(Notification(user_id=org.id("low"), title="Secret Patient", body="Secret Patient",
                                notification_type="LEAVE", reference_id="x", dedupe_key="same"))
    org.db.commit()
    org.db.expire_all()
    assert org.users["mr"].full_name == "Changed Name"
    assert org.db.query(Notification).filter(Notification.dedupe_key == "same").count() == 0
    assert len(logged) == 1 and "test:ref" in logged[0] and "Secret" not in logged[0]


def test_a_lost_transaction_and_the_operations_own_errors_are_never_hidden(org: Org, monkeypatch: pytest.MonkeyPatch) -> None:
    org.db.add(User(email=org.users["mr"].email, full_name="dup", role_id=org.users["mr"].role_id, hashed_password="x"))
    with pytest.raises(IntegrityError):
        _notify(org, "leave:1:SUBMITTED", "low")  # the caller's own pending row is wrong
    org.db.rollback()
    numbers = iter([7, 8])  # the database replaced the transaction in between
    monkeypatch.setattr(service_module, "_transaction_id", lambda _db: next(numbers))
    with pytest.raises(RuntimeError), service_module.isolated(org.db, "x"):
        raise RuntimeError("deadlock victim")


def test_rolled_back_operation_leaves_no_notification(org: Org) -> None:
    ref = f"leave:{next(_n) + 900000}:SUBMITTED"
    org.users["mr"].full_name = "Never Saved"
    assert _notify(org, ref, "low")
    org.db.rollback()
    assert org.told(ref) == {}


# ------------------------------------------------------------------ Hindi and lengths
def test_text_rules() -> None:
    zwj = "क्\u200dष और श्\u200cर"
    assert clean_text(f"  {zwj}\x00\x07 ") == zwj  # joiners stay, control characters go
    assert clean_text("क\u093c") == clean_text("\u0958")  # two ways to type the same letter are stored alike
    assert clean_text("a\nb\tc") == "a\nb\tc"
    assert clean_text("ok\ud83d") == "ok"  # half an emoji
    assert fit_title("क" * TITLE_COLUMN) == "क" * TITLE_COLUMN
    cut = fit_title("😀" * TITLE_COLUMN)
    assert cut.endswith("…") and utf16_units(cut) <= TITLE_COLUMN and set(cut) == {"😀", "…"}


def test_hindi_message_round_trip_and_limits(org: Org) -> None:
    title, body = "बैठक की सूचना", HINDI + " Meeting at HQ 🙂\nधन्यवाद"
    res = org.client.post(f"{API}/notifications", headers=org.h("admin"), json={"user_id": org.id("mr"), "title": title, "body": body})
    assert res.status_code == 201, res.text
    got = org.client.get(f"{API}/notifications/{res.json()['id']}", headers=org.h("mr")).json()
    assert (got["title"], got["body"]) == (title, body) and got["created_at"].endswith("Z")

    def send(t: str, b: str) -> int:
        return org.client.post(f"{API}/notifications/broadcasts", headers=org.h("mid"), json={
            "client_uuid": str(uuid.uuid4()), "audience_type": "TEAM", "title": t, "body": b}).status_code

    assert send("क" * 150, "ख" * 2000) == 201
    assert send("😀" * 150, "x\n" * 999 + "ab") == 201  # 300 UTF-16 units still fit the column
    assert send("क" * 151, "body") == send("title", "ख" * 2001) == send("   ", "body") == 422
    assert org.client.post(f"{API}/notifications", headers=org.h("admin"),
                           json={"user_id": 10**9, "title": "xx", "body": "yy"}).status_code == 404


# ------------------------------------------------------------------ announcements
def _send(org: Org, by: str, status: int = 201, **kw) -> dict:
    body = {"client_uuid": str(uuid.uuid4()), "title": "सूचना / Notice", "body": HINDI, **kw}
    res = org.client.post(f"{API}/notifications/broadcasts", headers=org.h(by), json=body)
    assert res.status_code == status, res.text
    return res.json()


def test_manager_reaches_own_subtree_only(org: Org) -> None:
    sent = _send(org, "mid", audience_type="TEAM")
    told = org.told(f"broadcast:{sent['id']}")
    assert set(told) == org.ids("low", "mr", "mr_mid") and sent["recipient_count"] == 3
    assert told[org.id("mr")].title == "सूचना / Notice" and told[org.id("mr")].body == HINDI
    assert set(org.told(f"broadcast:{_send(org, 'mid', audience_type='TEAM', manager_id=org.id('low'))['id']}")) == org.ids("mr")
    assert set(org.told(f"broadcast:{_send(org, 'mid', audience_type='USERS', user_ids=[org.id('mr')])['id']}")) == org.ids("mr")

    before = org.db.query(Notification).count()
    for audience in (
        {"audience_type": "ALL"}, {"audience_type": "ROLE", "role": "MR"},
        {"audience_type": "TEAM", "manager_id": org.id("other")}, {"audience_type": "TEAM", "manager_id": org.id("top")},
        {"audience_type": "USERS", "user_ids": [org.id("mr"), org.id("other_mr")]},
        {"audience_type": "USERS", "user_ids": [org.id("top")]}, {"audience_type": "USERS", "user_ids": [10**9]},
        {"audience_type": "TEAM", "is_important": True},
    ):
        _send(org, "mid", 403, **audience)
        if not audience.get("is_important"):
            res = org.client.post(f"{API}/notifications/broadcasts/preview", headers=org.h("mid"), json=audience)
            assert res.status_code == 403
    assert org.db.query(Notification).count() == before


def test_mr_cannot_use_any_announcement_endpoint(org: Org) -> None:
    _send(org, "mr", 403, audience_type="TEAM")
    h = org.h("mr")
    assert org.client.post(f"{API}/notifications/broadcasts/preview", headers=h, json={"audience_type": "TEAM"}).status_code == 403
    for path in ("broadcasts", "broadcasts/1", "broadcast-options"):
        assert org.client.get(f"{API}/notifications/{path}", headers=h).status_code == 403
    old = {"title": "Hello", "body": "Hello", "target_role": "ALL"}
    assert org.client.post(f"{API}/notifications/broadcast", headers=h, json=old).status_code == 403
    assert org.client.post(f"{API}/notifications/broadcast", headers=org.h("mid"), json=old).status_code == 403


def test_admin_audiences_and_validation(org: Org) -> None:
    active = {r[0] for r in org.db.query(User.id).filter(User.is_active, User.is_deleted.is_(False))}
    everyone = _send(org, "admin", audience_type="ALL", is_important=True, category="URGENT_ALERT")
    assert set(org.told(f"broadcast:{everyone['id']}")) == active - org.ids("admin") and everyone["is_important"] is True
    managers = _send(org, "admin", audience_type="ROLE", role="MANAGER")
    assert org.ids("top", "other") <= set(org.told(f"broadcast:{managers['id']}"))
    assert org.id("mr") not in org.told(f"broadcast:{managers['id']}")
    assert set(org.told(f"broadcast:{_send(org, 'admin', audience_type='TEAM', manager_id=org.id('other_top'))['id']}")) == org.ids("other", "other_mr")
    for bad in ({"audience_type": "TEAM"}, {"audience_type": "ROLE"}, {"audience_type": "USERS", "user_ids": []},
                {"audience_type": "USERS", "user_ids": [10**9]}, {"audience_type": "TEAM", "manager_id": org.id("mr")},
                {"audience_type": "ALL", "category": "MADE_UP"}, {"audience_type": "ALL", "client_uuid": "x"}):
        _send(org, "admin", 422, **bad)


def test_same_announcement_is_sent_once(org: Org) -> None:
    key = str(uuid.uuid4())
    first = _send(org, "mid", audience_type="TEAM", client_uuid=key)
    again = _send(org, "mid", 200, audience_type="TEAM", client_uuid=key)
    assert again["id"] == first["id"] and again["duplicate"] is True and first["duplicate"] is False
    assert len(org.told(f"broadcast:{first['id']}")) == 3
    assert _send(org, "admin", audience_type="TEAM", manager_id=org.id("mid"), client_uuid=key)["id"] != first["id"]


def test_history_reads_and_options(org: Org) -> None:
    mine = _send(org, "mid", audience_type="TEAM")
    theirs = _send(org, "other_top", audience_type="TEAM")
    nid = org.told(f"broadcast:{mine['id']}")[org.id("mr")].id
    assert org.client.post(f"{API}/notifications/{nid}/read", headers=org.h("mr")).status_code == 200
    page = org.client.get(f"{API}/notifications/broadcasts", headers=org.h("mid")).json()
    assert page["total"] == 1 and page["items"][0]["read_count"] == 1
    assert org.client.get(f"{API}/notifications/broadcasts/{theirs['id']}", headers=org.h("mid")).status_code == 404
    assert org.client.get(f"{API}/notifications/broadcasts/{theirs['id']}", headers=org.h("admin")).status_code == 200
    manager = org.client.get(f"{API}/notifications/broadcast-options", headers=org.h("mid")).json()
    assert [a["value"] for a in manager["audience_types"]] == ["TEAM", "USERS"]
    assert manager["team_size"] == 3 and manager["can_mark_important"] is False and manager["roles"] == []
    admin = org.client.get(f"{API}/notifications/broadcast-options", headers=org.h("admin")).json()
    assert [a["value"] for a in admin["audience_types"]] == ["ALL", "ROLE", "TEAM", "USERS"] and admin["can_mark_important"]


def test_old_broadcast_endpoint_keeps_its_contract(org: Org) -> None:
    res = org.client.post(f"{API}/notifications/broadcast", headers=org.h("admin"), json={
        "title": "Holiday", "body": HINDI, "notification_type": "announcement", "target_role": "MANAGER"})
    assert res.status_code == 200, res.text
    out = res.json()
    assert set(out) == {"sent_count", "target_role", "title", "message"}
    row = org.db.query(NotificationBroadcast).order_by(NotificationBroadcast.id.desc()).first()
    told = org.told(f"broadcast:{row.id}")
    assert out["sent_count"] == len(told) == row.recipient_count and told[org.id("top")].body == HINDI
    assert told[org.id("top")].notification_type == "ANNOUNCEMENT"


# ------------------------------------------------------------------ inbox
def test_old_format_rows_stay_readable_and_a_year_is_the_limit(org: Org) -> None:
    uid, now = org.id("mr"), datetime.utcnow()
    for days, ref in ((10, "broadcast-1"), (10, "broadcast-1"), (364, None), (366, "leave:1:APPROVED")):
        org.db.add(Notification(user_id=uid, title=f"d{days}", body="b", notification_type="ANNOUNCEMENT", reference_id=ref,
                                created_at=now - timedelta(days=days)))
    org.db.commit()
    rows = org.client.get(f"{API}/notifications", headers=org.h("mr")).json()
    assert [r["title"] for r in rows] == ["d10", "d10", "d364"]  # historical duplicates are left as they are
    assert all(r["target"] is None and r["action"] is None for r in rows)
    assert org.client.get(f"{API}/notifications/summary", headers=org.h("mr")).json() == {"unread_count": 3, "total_count": 3}
    assert org.client.get(f"{API}/notifications/{rows[0]['id']}", headers=org.h("low")).status_code == 404
    assert org.client.post(f"{API}/notifications/{rows[0]['id']}/read", headers=org.h("low")).status_code == 404
    assert org.client.delete(f"{API}/notifications/{rows[0]['id']}", headers=org.h("low")).status_code == 404
    assert org.db.query(Notification).filter(Notification.user_id == uid).count() == 4


# ------------------------------------------------------------------ push tokens and policy
def test_push_token_belongs_to_the_login_session_and_is_switched_off_at_logout(org: Org) -> None:
    first, second = (f"ExponentPushToken[{uuid.uuid4().hex}]" for _ in range(2))
    for token in (first, second):
        res = org.client.post(f"{API}/notifications/device-token", headers=org.h("mr"), json={"token": token, "platform": "ANDROID"})
        assert res.status_code == 200 and "session_id" not in res.json()
    org.db.expire_all()
    rows = {t.token: t for t in org.db.query(DeviceToken).filter(DeviceToken.user_id == org.id("mr"))}
    assert rows[second].is_active and rows[second].session_id and rows[second].device_id
    assert not rows[first].is_active and rows[first].deactivated_reason == "REPLACED"  # one token per phone

    def off(key: str) -> int:
        res = org.client.post(f"{API}/notifications/device-token/unregister", headers=org.h(key), json={"token": second})
        assert res.status_code == 200, res.text
        return res.json()["deactivated_count"]

    assert (off("low"), off("mr"), off("mr")) == (0, 1, 0)  # nobody can switch off someone else's phone


# reference -> (event, pushed, opens)
REFERENCES = {
    "leave:1:SUBMITTED": ("leave.submitted", True, ("LEAVE_APPROVAL", None, 1)),
    "leave:1:REJECTED": ("leave.decided", True, ("MY_LEAVES", None, 1)),
    "tp:1:SUBMITTED:2": ("tourplan.submitted", True, ("TEAM_TOUR_PLAN", None, 1)),
    "tp:1:RETURNED:2": ("tourplan.decided", True, ("MY_TOUR_PLAN", None, 1)),
    "tpar:1:CREATED": ("tourplan.area_requested", True, ("AREA_REQUEST", None, 1)),
    "tpcr:1:APPROVED": ("tourplan.change_decided", True, ("CHANGE_REQUEST", None, 1)),
    "task:1:ASSIGNED": ("task.assigned", True, ("TASK", None, 1)),
    "task:1:PROGRESS:2026-12-24": ("task.progress", False, ("TASK", None, 1)),
    "task:1:SUBMITTED:1": ("task.submitted", False, ("TASK", None, 1)),
    "task:1:APPROVED:1": ("task.approved", False, ("TASK", None, 1)),
    "task:1:REJECTED:1": ("task.sent_back", True, ("TASK", None, 1)),
    "task:1:OVERDUE:2026-12-24": ("task.overdue", True, ("TASK", None, 1)),
    "task:1:OVERDUE_CREATOR:2026-12-24": ("task.overdue_creator", False, ("TASK", None, 1)),
    "att:remind:IN:2026-12-24": ("attendance.reminder", True, ("HOME", None, None)),
    "review:VISIT:1:REJECTED:3": ("review.rejected", True, ("RECORD", "VISIT", 1)),
    "review:ATTENDANCE:1:APPROVED:3": ("review.approved", False, ("RECORD", "ATTENDANCE", 1)),
    "meeting:1:SUBMITTED": ("meeting.submitted", True, ("MEETING", None, 1)),
    "meeting:1:APPROVED": ("meeting.decided", True, ("MEETING", None, 1)),
    "customer:DOCTOR:1:CREATED": ("customer.created", False, ("CUSTOMER", "DOCTOR", 1)),
    "customer:CHEMIST:1:ASSIGNED:2": ("customer.assigned", False, ("CUSTOMER", "CHEMIST", 1)),
    "customer:STOCKIST:1:UNASSIGNED:2": ("customer.unassigned", False, None),
    "broadcast:1": ("broadcast", False, None),
    "sec:TOKEN_REUSE:none:2026122410": ("security.alert", True, ("SECURITY", "TOKEN_REUSE", None)),
    "broadcast-1": ("other", False, None),  # the format of the historical rows
    "101": ("other", False, None),
}


def test_catalog_policy() -> None:
    for ref, (key, pushed, target) in REFERENCES.items():
        assert (catalog.spec_for(ref).key, catalog.should_push(ref), catalog.target_for(ref)) == (key, pushed, target), ref
        # No ids, dates or amounts on the lock screen; the only digits allowed are those of the product name.
        assert not re.search(r"\d", " ".join(catalog.push_text(ref)).replace("MEDIATE360", ""))
    assert catalog.should_push("broadcast:1", is_important=True) and not catalog.should_push("task:1:APPROVED:1", is_important=True)


def test_every_reference_written_so_far_is_in_the_catalog(db_session: Session) -> None:
    """Runs last in this file: whatever the application raised in these tests must be a known event."""
    known = ("leave:", "tp:", "tpar:", "tpcr:", "task:", "att:", "review:", "meeting:", "customer:", "import:", "broadcast:", "sec:")
    refs = {r for (r,) in db_session.query(Notification.reference_id).distinct() if r and r.startswith(known)}
    assert refs and not [r for r in refs if catalog.spec_for(r).key == "other"]
