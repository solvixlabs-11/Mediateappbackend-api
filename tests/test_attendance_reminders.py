"""Forgotten punch-out from a previous day, and the 10:00 / 22:00 attendance reminders."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.attendance.models import Attendance
from app.modules.attendance.reminders import PUNCH_IN_TEXT, PUNCH_OUT_TEXT, run_reminders
from app.modules.notifications.models import Notification
from app.modules.settings import service as settings_service
from app.modules.users.models import User
from tests.test_security_hardening import PUNE, _mr_session

API = "/api/v1/attendance"
MONDAY = dt.date(2027, 1, 4)  # a working day (default weekly off: Sunday)
SUNDAY = dt.date(2027, 1, 3)


def _user_id(db: Session, email: str) -> int:
    return db.query(User.id).filter(User.email == email).scalar()


def _open_day(db: Session, user_id: int, day: dt.date) -> Attendance:
    att = Attendance(user_id=user_id, date=day, status="PRESENT",
                     check_in_time=dt.datetime.combine(day, dt.time(3, 30)), check_in_latitude=PUNE["latitude"],
                     check_in_longitude=PUNE["longitude"])
    db.add(att)
    db.commit()
    return att


def _ist(day: dt.date, hh: int, mm: int) -> dt.datetime:
    """Naive UTC for an IST wall-clock time."""
    return dt.datetime.combine(day, dt.time(hh, mm)) - dt.timedelta(hours=5, minutes=30)


def _reminders(db: Session, uid: int, text: str) -> int:
    return db.query(Notification).filter(Notification.user_id == uid, Notification.body == text).count()


# ------------------------------------------------------------------ forgotten punch-out
def test_previous_day_must_be_punched_out_before_todays_punch_in(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    headers, _, email = _mr_session(client, admin_headers)
    uid = _user_id(db_session, email)
    yesterday = ist_today() - dt.timedelta(days=1)
    att_id = _open_day(db_session, uid, yesterday).id

    pending = client.get(f"{API}/pending-punch-out", headers=headers)
    assert pending.status_code == 200 and pending.json()["date"] == yesterday.isoformat()

    blocked = client.post(f"{API}/check-in", json=PUNE, headers=headers)
    assert blocked.status_code == 409 and blocked.headers.get("X-Error-Code") == "PREVIOUS_PUNCH_OUT_PENDING"
    assert yesterday.strftime("%d %b %Y") in blocked.json()["detail"]

    done = client.post(f"{API}/pending-punch-out", json=PUNE, headers=headers)
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["id"] == att_id and body["check_out_time"] and body["total_work_minutes"] is None
    assert "Late punch-out" in body["remarks"]

    assert client.get(f"{API}/pending-punch-out", headers=headers).json() is None
    assert client.post(f"{API}/pending-punch-out", json=PUNE, headers=headers).status_code == 409  # nothing left
    today = client.post(f"{API}/check-in", json=PUNE, headers=headers)
    assert today.status_code in (200, 201), today.text  # punch-in works right away


def test_normal_flow_and_old_open_records_are_unaffected(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    headers, _, email = _mr_session(client, admin_headers)
    uid = _user_id(db_session, email)
    _open_day(db_session, uid, ist_today() - dt.timedelta(days=30))  # older than the 7-day window
    assert client.get(f"{API}/pending-punch-out", headers=headers).json() is None
    assert client.post(f"{API}/check-in", json=PUNE, headers=headers).status_code in (200, 201)
    out = client.post(f"{API}/check-out", json=PUNE, headers=headers)
    assert out.status_code == 200 and out.json()["total_work_minutes"] is not None  # normal punch-out unchanged


def test_pending_punch_out_is_own_record_only(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    owner_headers, _, owner_email = _mr_session(client, admin_headers)
    other_headers, _, _ = _mr_session(client, admin_headers)
    _open_day(db_session, _user_id(db_session, owner_email), ist_today() - dt.timedelta(days=1))
    assert client.get(f"{API}/pending-punch-out", headers=other_headers).json() is None
    assert client.post(f"{API}/pending-punch-out", json=PUNE, headers=other_headers).status_code == 409
    assert client.get(f"{API}/pending-punch-out", headers=owner_headers).json() is not None


# ------------------------------------------------------------------ reminders
def test_punch_in_reminder_once_on_working_days_only(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    _, _, email = _mr_session(client, admin_headers)
    uid = _user_id(db_session, email)
    run_reminders(db_session, _ist(MONDAY, 9, 50))
    assert _reminders(db_session, uid, PUNCH_IN_TEXT) == 0  # before 10:00
    run_reminders(db_session, _ist(MONDAY, 10, 5))
    run_reminders(db_session, _ist(MONDAY, 10, 20))  # repeated run: no duplicate
    assert _reminders(db_session, uid, PUNCH_IN_TEXT) == 1
    run_reminders(db_session, _ist(SUNDAY, 10, 5))  # weekly off
    assert _reminders(db_session, uid, PUNCH_IN_TEXT) == 1

    _, _, email2 = _mr_session(client, admin_headers)
    uid2 = _user_id(db_session, email2)
    _open_day(db_session, uid2, MONDAY)  # already punched in
    run_reminders(db_session, _ist(MONDAY, 10, 35))
    assert _reminders(db_session, uid2, PUNCH_IN_TEXT) == 0


def test_punch_out_reminder_at_night_only_while_still_punched_in(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    _, _, email = _mr_session(client, admin_headers)
    uid = _user_id(db_session, email)
    att = _open_day(db_session, uid, MONDAY)
    run_reminders(db_session, _ist(MONDAY, 21, 50))
    assert _reminders(db_session, uid, PUNCH_OUT_TEXT) == 0
    run_reminders(db_session, _ist(MONDAY, 22, 5))
    run_reminders(db_session, _ist(MONDAY, 22, 20))
    assert _reminders(db_session, uid, PUNCH_OUT_TEXT) == 1

    _, _, email2 = _mr_session(client, admin_headers)
    uid2 = _user_id(db_session, email2)
    closed = _open_day(db_session, uid2, MONDAY)
    closed.check_out_time = dt.datetime.combine(MONDAY, dt.time(12, 0))
    db_session.commit()
    run_reminders(db_session, _ist(MONDAY, 22, 35))
    assert _reminders(db_session, uid2, PUNCH_OUT_TEXT) == 0
    assert att.id  # the open record itself is never touched by a reminder
    db_session.refresh(att)
    assert att.check_out_time is None


def test_reminders_can_be_switched_off(
    client: TestClient, admin_headers: dict[str, str], db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, email = _mr_session(client, admin_headers)
    uid = _user_id(db_session, email)
    monkeypatch.setitem(settings_service._SETTINGS_CACHE, "attendance.reminders_enabled", "OFF")
    run_reminders(db_session, _ist(dt.date(2027, 1, 5), 10, 5))
    assert _reminders(db_session, uid, PUNCH_IN_TEXT) == 0
