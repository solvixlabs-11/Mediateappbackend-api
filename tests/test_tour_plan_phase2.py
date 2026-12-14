"""Monthly Tour Plan, Phase 2: several areas / Working With people per day, Holiday Master and pre-fill, submission
cutoff with Admin override, deviations tied to plan days, and the data copy of migration ``y9a0b1c2d3e4``.

Decisions under test (owner's answers D1-D4): areas, not routes; several areas and several Working With people per
day; an MR's change request is decided by the MR's current Manager (Admin can still decide); off-plan visits are
allowed and tagged, an APPROVED deviation lets an off-plan visit through when enforcement is ON.
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.core.timezone import ist_today
from app.modules.dcr.models import DcrVisit
from app.modules.deviations.models import RouteDeviation
from app.modules.leaves.models import LeaveRequest
from app.modules.tourplan import calendar_rules
from app.modules.tourplan.models import TpEntryArea, TpEntryWorkingWith, TpMonthlyPlan, TpPlanEntry
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _visit, team  # noqa: F401
from tests.test_tour_plan_v2 import (
    API,
    _areas,
    _customer,
    _day,
    _enable,
    _entry,
    _give,
    _next_month,
    _plan_today,
    _save,
    _submit,
)

ROOT = Path(__file__).resolve().parents[1]
HOL = "/api/v1/holidays"


def _settings(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    keys = {"weekly": calendar_rules.WEEKLY_OFF_KEY, "alt": calendar_rules.ALT_SATURDAY_KEY,
            "cutoff": calendar_rules.CUTOFF_KEY}
    mapped = {keys[k]: v for k, v in values.items()}
    monkeypatch.setattr(calendar_rules, "_setting", lambda db, key, default: mapped.get(key, default).strip().upper())


def _weekday(year: int, month: int, start: int = 3) -> dt.date:
    """A Monday-Friday date of the month from day ``start`` on (never a weekly off under the default rule)."""
    d = dt.date(year, month, start)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


# ------------------------------------------------------------------ several areas / Working With per day (D2)
def test_a_day_holds_several_areas_and_working_with_people(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    a1, a2, a3 = _areas(3)
    _give(client, team.admin, team.id_a, a1, a2)
    body = {"work_date": _day(year, month, 1), "day_type": "WORKING", "area_ids": [a1, a2, a1],
            "working_with_user_ids": [team.id_mgr_a, team.id_b]}
    res = _save(client, team.mr_a, year, month, [body])
    assert res.status_code == 200, res.text
    entry = res.json()["entries"][0]
    assert [a["area"]["id"] for a in entry["areas"]] == [a1, a2]  # duplicates dropped, order kept
    assert entry["area"]["id"] == a1  # the first area stays on the entry for older clients
    assert [p["id"] for p in entry["working_with_people"]] == [team.id_mgr_a, team.id_b]
    assert entry["working_with"]["id"] == team.id_mgr_a
    with TestingSessionLocal() as db:
        assert db.query(TpEntryArea).filter_by(entry_id=entry["id"]).count() == 2
        assert db.query(TpEntryWorkingWith).filter_by(entry_id=entry["id"]).count() == 2
    not_held = _save(client, team.mr_a, year, month, [{**body, "area_ids": [a1, a3]}])
    assert not_held.status_code == 422  # every area must be assigned to the employee
    assert {o["id"] for o in res.json()["working_with_options"]} == {team.id_mgr_a, team.id_b}
    # a later save with one area replaces the child rows
    one = _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a2)])
    assert [a["area"]["id"] for a in one.json()["entries"][0]["areas"]] == [a2]
    assert one.json()["entries"][0]["working_with_people"] == []
    sub = _submit(client, team.mr_a, year, month)
    assert sub.status_code == 200, sub.text


def test_working_day_limits(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    areas = _areas(6)
    _give(client, team.admin, team.id_a, *areas)
    too_many = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 1), "day_type": "WORKING",
                                                       "area_ids": areas}])
    assert too_many.status_code == 422
    none = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 1), "day_type": "WORKING"}])
    assert none.status_code == 422
    off = _save(client, team.mr_a, year, month, [{"work_date": _day(year, month, 1), "day_type": "LEAVE"},
                                                 {"work_date": _day(year, month, 2), "day_type": "MEETING"}])
    assert off.status_code == 200, off.text
    assert [e["areas"] for e in off.json()["entries"]] == [[], []]
    assert off.json()["leaves"] == 1 and off.json()["meetings"] == 1


def test_multi_area_day_authorises_every_area_under_enforcement(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    a1, a2, a3 = _areas(3)
    _give(client, team.admin, team.id_a, a1, a2, a3)
    c1, c2, c3 = (_customer(client, team.mr_a, a) for a in (a1, a2, a3))
    _enable(monkeypatch)
    _plan_today(client, team, team.mr_a, team.id_a, {"day_type": "WORKING", "area_ids": [a1, a2]}, team.mgr_a)
    assert _visit(client, team.mr_a, "DOCTOR", c1).status_code in (200, 201)
    assert _visit(client, team.mr_a, "DOCTOR", c2).status_code in (200, 201)
    bad = _visit(client, team.mr_a, "DOCTOR", c3)
    assert bad.status_code == 422 and bad.headers["X-Error-Code"] == "TOUR_AREA_MISMATCH"


def test_leave_and_meeting_days_block_visits_under_enforcement(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    cid = _customer(client, team.mr_a, a1)
    _enable(monkeypatch)
    _plan_today(client, team, team.mr_a, team.id_a, {"day_type": "LEAVE"}, team.mgr_a)
    res = _visit(client, team.mr_a, "DOCTOR", cid)
    assert res.status_code == 422 and res.headers["X-Error-Code"] == "NOT_WORKING_DAY"
    assert "leave" in res.json()["detail"]


# ------------------------------------------------------------------ deviations tied to plan days (D4)
def test_approved_deviation_lets_an_off_plan_visit_through_and_is_linked(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    off_area = _customer(client, team.mr_a, a2)
    plan_id = _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    with TestingSessionLocal() as db:
        entry_id = db.query(TpPlanEntry.id).filter_by(plan_id=plan_id, work_date=ist_today()).scalar()
    dev = client.post("/api/v1/deviations", headers=team.mr_a,
                      json={"deviation_date": ist_today().isoformat(), "area_id": a2, "reason": "Camp moved"})
    assert dev.status_code == 201, dev.text
    assert dev.json()["plan_entry_id"] == entry_id  # tied to the approved plan day
    _enable(monkeypatch)
    pending = _visit(client, team.mr_a, "DOCTOR", off_area)
    assert pending.status_code == 422  # a pending deviation does not authorise the visit
    assert client.post(f"/api/v1/deviations/{dev.json()['id']}/approve", headers=team.mgr_a).status_code == 200
    ok = _visit(client, team.mr_a, "DOCTOR", off_area)
    assert ok.status_code in (200, 201), ok.text
    with TestingSessionLocal() as db:
        v = db.get(DcrVisit, int(ok.json()["id"]))
        assert (v.plan_entry_id, v.is_off_plan, v.off_plan_reason, v.deviation_id) == (
            entry_id, True, "TOUR_AREA_MISMATCH", dev.json()["id"])


def test_off_plan_visit_is_linked_to_a_pending_deviation_when_enforcement_is_off(client: TestClient, team: Team) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    off_area, in_area = _customer(client, team.mr_a, a2), _customer(client, team.mr_a, a1)
    _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    dev = client.post("/api/v1/deviations", headers=team.mr_a,
                      json={"deviation_date": ist_today().isoformat(), "area_id": a2}).json()
    off = _visit(client, team.mr_a, "DOCTOR", off_area)
    on = _visit(client, team.mr_a, "DOCTOR", in_area)
    with TestingSessionLocal() as db:
        assert db.get(DcrVisit, int(off.json()["id"])).deviation_id == dev["id"]
        assert db.get(DcrVisit, int(on.json()["id"])).deviation_id is None  # on-plan visits carry no deviation


def test_deviation_without_an_approved_plan_has_no_plan_link(client: TestClient, team: Team) -> None:
    a1 = _areas(1)[0]
    dev = client.post("/api/v1/deviations", headers=team.mr_a,
                      json={"deviation_date": ist_today().isoformat(), "area_id": a1})
    assert dev.status_code == 201 and dev.json()["plan_entry_id"] is None
    with TestingSessionLocal() as db:
        assert db.get(RouteDeviation, dev.json()["id"]).plan_entry_id is None


# ------------------------------------------------------------------ Holiday Master
def test_holiday_master_is_read_by_all_and_maintained_by_admin(client: TestClient, team: Team) -> None:
    year, month = _next_month()
    day = _weekday(year, month)
    body = {"holiday_date": day.isoformat(), "name": "Founders Day", "holiday_type": "COMPANY"}
    for headers in (team.mr_a, team.mgr_a):
        assert client.post(HOL, headers=headers, json=body).status_code == 403
    made = client.post(HOL, headers=team.admin, json=body)
    assert made.status_code == 201, made.text
    hid = made.json()["id"]
    assert client.post(HOL, headers=team.admin, json=body).status_code == 409  # one per date and state
    listed = client.get(HOL, headers=team.mr_a, params={"year": year, "month": month}).json()
    assert hid in {h["id"] for h in listed}
    assert "COMPANY" in {t["code"] for t in client.get(f"{HOL}/types", headers=team.mr_a).json()}
    state_less = client.post(HOL, headers=team.admin, json={**body, "holiday_type": "STATE"})
    assert state_less.status_code == 422  # a state holiday needs its state
    changed = client.put(f"{HOL}/{hid}", headers=team.admin, json={**body, "name": "Foundation Day"})
    assert changed.status_code == 200 and changed.json()["name"] == "Foundation Day"
    assert client.put(f"{HOL}/{hid}", headers=team.mr_a, json=body).status_code == 403
    assert client.delete(f"{HOL}/{hid}", headers=team.mr_a).status_code == 403
    assert client.delete(f"{HOL}/{hid}", headers=team.admin).status_code == 204
    assert hid not in {h["id"] for h in client.get(HOL, headers=team.mr_a, params={"year": year}).json()}


def test_prefill_suggests_holidays_weekly_offs_and_approved_leave(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    year, month = _next_month()
    holiday = _weekday(year, month, 3)
    leave_day = _weekday(year, month, holiday.day + 1)
    pending_day = _weekday(year, month, leave_day.day + 1)
    assert client.post(HOL, headers=team.admin, json={"holiday_date": holiday.isoformat(), "name": "Festival"}
                       ).status_code == 201
    with TestingSessionLocal() as db:
        for d, st in ((leave_day, "APPROVED"), (pending_day, "PENDING")):
            db.add(LeaveRequest(user_id=team.id_a, leave_type="CASUAL", start_date=d, end_date=d, days_count=1,
                                reason="family", status=st))
        db.commit()
    _settings(monkeypatch, weekly="SAT,SUN")
    res = client.get(f"{API}/me/{year}/{month}/prefill", headers=team.mr_a)
    assert res.status_code == 200, res.text
    days = {d["work_date"]: d for d in res.json()["days"]}
    assert days[holiday.isoformat()]["day_type"] == "HOLIDAY" and days[holiday.isoformat()]["label"]
    assert days[leave_day.isoformat()]["day_type"] == "LEAVE"
    assert pending_day.isoformat() not in days  # only APPROVED leave is pre-filled
    weekends = {d for d in calendar_rules.month_days(year, month) if d.weekday() >= 5}
    assert {dt.date.fromisoformat(k) for k, v in days.items() if v["day_type"] == "WEEKLY_OFF"} == weekends - {holiday}
    other = client.get(f"{API}/me/{year}/{month}/prefill", headers=team.mr_b).json()["days"]
    assert leave_day.isoformat() not in {d["work_date"] for d in other}  # leave is per employee
    by_admin = client.get(f"{API}/admin/{team.id_a}/{year}/{month}/prefill", headers=team.admin)
    assert by_admin.status_code == 200 and len(by_admin.json()["days"]) == len(days)
    assert client.get(f"{API}/admin/{team.id_a}/{year}/{month}/prefill", headers=team.mgr_a).status_code == 403
    nothing = client.get(f"{API}/me/{year}/{month}/prefill", headers=team.admin)
    assert nothing.status_code == 200 and nothing.json()["days"] == []  # Admin has no plan of their own


def test_alternate_saturdays_are_weekly_offs(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, weekly="SUN", alt="2,4")
    with TestingSessionLocal() as db:
        offs = calendar_rules.weekly_off_dates(db, 2027, 1)
    saturdays = [d for d in calendar_rules.month_days(2027, 1) if d.weekday() == 5]
    assert saturdays[1] in offs and saturdays[3] in offs and saturdays[0] not in offs and saturdays[2] not in offs
    assert all(d in offs for d in calendar_rules.month_days(2027, 1) if d.weekday() == 6)


# ------------------------------------------------------------------ submission cutoff and Admin override
def test_cutoff_blocks_a_late_owner_submission_until_admin_allows_it(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = ist_today()
    if today.day == 1:
        pytest.skip("the deadline (day 1 of this month) has not passed on the 1st")
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    assert _save(client, team.mr_a, year, month, [_entry(_day(year, month, 1), a1)]).status_code == 200
    override = f"{API}/admin/{team.id_a}/{year}/{month}/cutoff-override"
    assert client.post(override, headers=team.admin, json={"remarks": "travel"}).status_code == 409  # no cutoff yet
    _settings(monkeypatch, cutoff="1")  # next month's plan was due on day 1 of this month
    plan = client.get(f"{API}/me/{year}/{month}", headers=team.mr_a).json()
    assert plan["cutoff_passed"] is True and plan["submission_deadline"] == dt.date(today.year, today.month, 1).isoformat()
    late = _submit(client, team.mr_a, year, month)
    assert late.status_code == 422 and "Ask your Admin" in late.text
    assert client.post(override, headers=team.mr_a, json={"remarks": "travel"}).status_code == 403
    assert client.post(override, headers=team.mgr_a, json={"remarks": "travel"}).status_code == 403
    assert client.post(override, headers=team.admin, json={"remarks": "x"}).status_code == 422  # reason needed
    allowed = client.post(override, headers=team.admin, json={"remarks": "Was travelling"})
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["cutoff_override"] is True and allowed.json()["cutoff_override_reason"] == "Was travelling"
    sub = _submit(client, team.mr_a, year, month)
    assert sub.status_code == 200, sub.text
    history = client.get(f"{API}/{sub.json()['id']}/history", headers=team.admin).json()
    assert "CUTOFF_OVERRIDE" in {h["action"] for h in history}


def test_cutoff_does_not_bind_admin_submitting_on_behalf(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    if ist_today().day == 1:
        pytest.skip("the deadline has not passed on the 1st")
    year, month = _next_month()
    a1 = _areas(1)[0]
    _give(client, team.admin, team.id_a, a1)
    _settings(monkeypatch, cutoff="1")
    put = client.put(f"{API}/admin/{team.id_a}/{year}/{month}", headers=team.admin,
                     json={"entries": [_entry(_day(year, month, 1), a1)]})
    assert put.status_code == 200, put.text
    sub = client.post(f"{API}/admin/{team.id_a}/{year}/{month}/submit", headers=team.admin)
    assert sub.status_code == 200, sub.text


# ------------------------------------------------------------------ migration y9a0b1c2d3e4 data copy
def _insert(conn, table: str, values: dict) -> None:
    filler = {"INTEGER": 0, "BIGINT": 0, "BOOLEAN": 0, "FLOAT": 0.0, "DATE": "2026-12-01",
              "DATETIME": "2026-12-01 10:00:00", "TIME": "09:00:00"}
    values = dict(values)
    for col in sa.inspect(conn).get_columns(table):
        if not col["nullable"] and col["name"] not in values and col.get("default") is None:
            values[col["name"]] = filler.get(str(col["type"]).split("(")[0], "X")
    conn.execute(sa.text(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join(':' + k for k in values)})"),
                 values)


def test_migration_copies_existing_days_and_dated_holidays(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'phase2.db').as_posix()}"
    env = {**os.environ, "ENVIRONMENT": "development", "DATABASE_URL": url}

    def alembic(*args: str) -> None:
        res = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=300)
        assert res.returncode == 0, res.stderr[-2000:]

    alembic("upgrade", "x8f9a0b1c2d3")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            _insert(conn, "roles", {"id": 1, "name": "MR", "code": "MR"})
            for uid in (1, 2):
                _insert(conn, "users", {"id": uid, "email": f"u{uid}@example.test", "full_name": f"U{uid}",
                                        "role_id": 1, "is_active": 1, "is_deleted": 0})
            _insert(conn, "tp_monthly_plans", {"id": 1, "employee_id": 1, "plan_year": 2027, "plan_month": 1,
                                               "status": "DRAFT", "owner_role": "MR", "is_deleted": 0})
            _insert(conn, "tp_plan_entries", {"id": 1, "plan_id": 1, "work_date": "2027-01-04", "day_type": "WORKING",
                                              "area_id": 7, "working_with_user_id": 2, "created_by": 1})
            _insert(conn, "tp_plan_entries", {"id": 2, "plan_id": 1, "work_date": "2027-01-03",
                                              "day_type": "WEEKLY_OFF", "created_by": 1})
            _insert(conn, "master_items", {"id": 1, "type": "HOLIDAY", "code": "HOL-2027-01-26",
                                           "name": "2027-01-26: Republic Day", "description": "NATIONAL",
                                           "is_active": 1, "is_deleted": 0})
            _insert(conn, "master_items", {"id": 2, "type": "HOLIDAY", "code": "HOL-X", "name": "No date here",
                                           "is_active": 1, "is_deleted": 0})
        alembic("upgrade", "head")
        alembic("upgrade", "head")  # re-running copies nothing twice
        with engine.connect() as conn:
            areas = conn.execute(sa.text("SELECT entry_id, area_id, area_request_id FROM tp_entry_areas")).all()
            people = conn.execute(sa.text("SELECT entry_id, user_id FROM tp_entry_working_with")).all()
            holidays = conn.execute(sa.text("SELECT holiday_date, name FROM holidays")).all()
        assert [tuple(r) for r in areas] == [(1, 7, None)]  # the non-working day has no area row
        assert [tuple(r) for r in people] == [(1, 2)]
        assert [(str(r[0])[:10], r[1]) for r in holidays] == [("2027-01-26", "Republic Day")]
        alembic("downgrade", "x8f9a0b1c2d3")
        with engine.connect() as conn:
            tables = set(sa.inspect(conn).get_table_names())
            assert not {"holidays", "tp_entry_areas", "tp_entry_working_with"} & tables
            assert conn.execute(sa.text("SELECT COUNT(*) FROM tp_plan_entries")).scalar() == 2
    finally:
        engine.dispose()


def test_models_register_the_new_tables() -> None:
    from app.db.base import Base

    assert {"holidays", "tp_entry_areas", "tp_entry_working_with"} <= set(Base.metadata.tables)
    assert "cutoff_override_by" in TpMonthlyPlan.__table__.c
