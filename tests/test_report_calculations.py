"""Report numbers and filters: attendance for a month, list filters, status filter, period handling."""

# ruff: noqa: F811
from __future__ import annotations

import calendar
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.modules.attendance.models import Attendance
from app.modules.customers.models import Doctor
from app.modules.dcr.models import DcrVisit
from app.modules.tourplan.calendar_rules import holidays_for, weekly_off_dates
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _make, team  # noqa: F401

API = "/api/v1/reports"
YEAR, MONTH = 2026, 11  # a finished month


@pytest.fixture(autouse=True)
def _catalog_rows() -> None:
    from seed import seed_report_definitions

    with TestingSessionLocal() as db:
        seed_report_definitions.run(db)
        db.commit()


def _run(client: TestClient, headers: dict, key: str, filters: dict):
    return client.post(f"{API}/{key}/run", headers=headers, json={"filters": filters, "page_size": 100})


def test_attendance_report_counts_the_month_from_real_calendar(client: TestClient, team: Team) -> None:
    days = [dt.date(YEAR, MONTH, d) for d in range(1, calendar.monthrange(YEAR, MONTH)[1] + 1)]
    with TestingSessionLocal() as db:
        offs = weekly_off_dates(db, YEAR, MONTH)
        hols = set(holidays_for(db, team.id_a, YEAR, MONTH))
        working = [d for d in days if d not in offs and d not in hols]
        for d in working[:3]:  # present 3 working days, the first one without a punch-out
            db.add(Attendance(user_id=team.id_a, date=d, status="PRESENT",
                              check_in_time=dt.datetime.combine(d, dt.time(4, 0)),
                              check_out_time=None if d == working[0] else dt.datetime.combine(d, dt.time(12, 0))))
        db.add(Attendance(user_id=team.id_a, date=dt.date(YEAR, MONTH - 1, 30), status="PRESENT",
                          check_in_time=dt.datetime(YEAR, MONTH - 1, 30, 4)))  # outside the month: not counted
        db.commit()
    res = _run(client, team.mr_a, "mr_attendance", {"month": str(MONTH), "year": str(YEAR)})
    assert res.status_code == 200, res.text
    row = res.json()["rows"][0]
    assert row["working_days"] == len(working)
    assert row["present_days"] == 3
    assert row["absent_days"] == len(working) - 3
    assert row["weekly_offs"] == len([d for d in days if d in offs])
    assert row["missed_punch_outs"] == 1
    assert row["attendance_pct"] == f"{round(3 / len(working) * 100, 1)}%"


def test_doctor_list_status_filter_is_applied(client: TestClient, team: Team) -> None:
    active, inactive = _make(client, team.mr_a, "DOCTOR"), _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        names = {i: db.get(Doctor, i).full_name for i in (active, inactive)}
        db.get(Doctor, inactive).is_active = False
        db.commit()
    only_inactive = {r["name"] for r in _run(client, team.mr_a, "doctor_list", {"status": "INACTIVE"}).json()["rows"]}
    only_active = {r["name"] for r in _run(client, team.mr_a, "doctor_list", {"status": "ACTIVE"}).json()["rows"]}
    assert names[inactive] in only_inactive and names[active] not in only_inactive
    assert names[active] in only_active and names[inactive] not in only_active


def test_daily_call_report_status_filter_and_deleted_visits(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    day = dt.date(YEAR, MONTH, 10)
    with TestingSessionLocal() as db:
        for status, deleted in (("SUBMITTED", None), ("APPROVED", None), ("APPROVED", dt.datetime.utcnow())):
            db.add(DcrVisit(user_id=team.id_a, dcr_date=day, customer_type="DOCTOR", doctor_id=doc,
                            call_time=dt.datetime.combine(day, dt.time(5, 0)), status=status, deleted_at=deleted))
        db.commit()
    period = {"month": str(MONTH), "year": str(YEAR)}
    every = _run(client, team.mr_a, "daily_call_report", period).json()["rows"]
    assert len(every) == 1 and every[0]["total_calls"] == 2 and every[0]["status"] == "MIXED"  # deleted not counted
    approved = _run(client, team.mr_a, "daily_call_report", {**period, "status": "APPROVED"}).json()["rows"]
    assert approved[0]["total_calls"] == 1 and approved[0]["status"] == "APPROVED"
    assert approved[0]["first_call"] == "10:30 AM"  # 05:00 UTC shown in IST


def test_old_financial_year_filter_and_month_names_still_work(client: TestClient, team: Team) -> None:
    # Nov 2026 is in financial year 2026-27 ("2627"); month may come as a name
    res = _run(client, team.mr_a, "mr_attendance", {"month": "NOVEMBER", "financial_year": "2627"})
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["filters"]["year"] == 2026


def test_financial_year_is_no_longer_offered(client: TestClient, team: Team) -> None:
    items = client.get(API, headers=team.admin, params={"page_size": 100}).json()["items"]
    for item in items:
        names = [f["name"] for f in item["filter_schema"].get("fields", [])]
        assert "financial_year" not in names, item["key"]


# ------------------------------------------------------------------ second review pass
import uuid  # noqa: E402

from app.core.timezone import ist_today  # noqa: E402
from app.modules.dcr.models import PlannedVisit  # noqa: E402
from app.modules.leaves.models import LeaveRequest  # noqa: E402
from app.modules.territories.models import Territory, UserTerritoryAssignment  # noqa: E402


def _visit_row(uid: int, doc: int, day: dt.date, hour_utc: int = 5, **extra) -> DcrVisit:
    return DcrVisit(user_id=uid, dcr_date=day, customer_type="DOCTOR", doctor_id=doc,
                    call_time=dt.datetime.combine(day, dt.time(hour_utc, 0)), status="SUBMITTED", **extra)


def test_management_summary_never_counts_another_teams_calls(client: TestClient, team: Team) -> None:
    doc_c = _make(client, team.mr_c, "DOCTOR")
    day = dt.date(YEAR, MONTH, 12)
    code = f"T{uuid.uuid4().hex[:8]}"
    with TestingSessionLocal() as db:
        terr = Territory(name=f"Terr {code}", code=code, headquarters="HQ", is_active=True)
        db.add(terr)
        db.flush()
        db.add(UserTerritoryAssignment(user_id=team.id_c, territory_id=terr.id))  # MR C: the other team
        db.add(_visit_row(team.id_c, doc_c, day))
        db.commit()
    period = {"date_range": {"from": f"{YEAR}-{MONTH:02d}-01", "to": f"{YEAR}-{MONTH:02d}-30"}}
    mgr_a = _run(client, team.mgr_a, "management_summary", period).json()["rows"]
    assert f"Terr {code}" not in {r["territory"] for r in mgr_a}  # neither the territory nor its calls
    admin = {r["territory"]: r for r in _run(client, team.admin, "management_summary", period).json()["rows"]}
    assert admin[f"Terr {code}"]["calls_done"] == 1 and admin[f"Terr {code}"]["active_mrs"] == 1


def test_doctor_time_of_day_and_quarters_are_real(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 2, 3), hour_utc=3))   # 08:30 IST -> morning, Q1
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 8, 3), hour_utc=12))  # 17:30 IST -> evening, Q3
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 8, 4), hour_utc=12, deleted_at=dt.datetime.utcnow()))
        db.commit()
    year = {"year": str(YEAR)}
    yearly = {r["doctor"]: r for r in _run(client, team.mgr_a, "doctor_yearly_summary", year).json()["rows"]}
    row = next(r for r in yearly.values() if r["annual_total"])
    assert (row["q1"], row["q2"], row["q3"], row["q4"], row["annual_total"]) == (1, 0, 1, 0, 2)
    rng = {"date_range": {"from": f"{YEAR}-08-01", "to": f"{YEAR}-08-31"}}
    split = _run(client, team.mgr_a, "doctor_type_wise", rng).json()["rows"]
    assert [r["total_calls"] for r in split] == [0, 1]  # the August call was in the evening


def test_deviation_report_uses_plans_off_plan_tags_and_period(client: TestClient, team: Team) -> None:
    doc1, doc2 = _make(client, team.mr_a, "DOCTOR"), _make(client, team.mr_a, "DOCTOR")
    day = dt.date(YEAR, MONTH, 16)
    with TestingSessionLocal() as db:
        db.add(PlannedVisit(user_id=team.id_a, plan_date=day, customer_type="DOCTOR", doctor_id=doc1, status="PLANNED"))
        db.add(PlannedVisit(user_id=team.id_a, plan_date=day, customer_type="DOCTOR", doctor_id=doc2, status="PLANNED"))
        db.add(_visit_row(team.id_a, doc1, day))                     # plan 1 done
        db.add(_visit_row(team.id_a, doc2, day + dt.timedelta(1), is_off_plan=True))  # wrong day, off-plan
        db.commit()
    rows = _run(client, team.mr_a, "deviation_report",
                {"date_range": {"from": f"{YEAR}-{MONTH:02d}-01", "to": f"{YEAR}-{MONTH:02d}-30"}}).json()["rows"]
    me = rows[0]
    assert (me["planned"], me["completed"], me["adherence_pct"], me["off_plan_calls"]) == (2, 1, "50.0%", 1)
    assert me["deviation_type"] == "MODERATE_DEVIATION"


def test_pending_dcr_not_seen_leave_and_punching_follow_the_period(client: TestClient, team: Team) -> None:
    doc_seen, doc_unseen = _make(client, team.mr_a, "DOCTOR"), _make(client, team.mr_a, "DOCTOR")
    d1, d2 = dt.date(YEAR, MONTH, 18), dt.date(YEAR, MONTH, 19)
    with TestingSessionLocal() as db:
        names = {i: db.get(Doctor, i).full_name for i in (doc_seen, doc_unseen)}
        for d, out in ((d1, dt.datetime.combine(d1, dt.time(12))), (d2, dt.datetime.combine(d2 + dt.timedelta(1), dt.time(4)))):
            db.add(Attendance(user_id=team.id_a, date=d, status="PRESENT",
                              check_in_time=dt.datetime.combine(d, dt.time(4)), check_out_time=out))
        db.add(_visit_row(team.id_a, doc_seen, d1))
        db.add(_visit_row(team.id_b, doc_unseen, d1))  # someone else's call does not make it "seen" for MR A
        db.add(LeaveRequest(user_id=team.id_a, leave_type="CASUAL", start_date=dt.date(YEAR, MONTH, 29),
                            end_date=dt.date(YEAR, MONTH + 1, 2), days_count=4, reason="x", status="APPROVED"))
        db.add(LeaveRequest(user_id=team.id_a, leave_type="CASUAL", start_date=dt.date(YEAR, 1, 5),
                            end_date=dt.date(YEAR, 1, 6), days_count=2, reason="old", status="APPROVED"))
        db.commit()
    rng = {"date_range": {"from": f"{YEAR}-{MONTH:02d}-15", "to": f"{YEAR}-{MONTH:02d}-30"}}
    pending = {r["date"]: r["status"] for r in _run(client, team.mr_a, "pending_dcr", rng).json()["rows"]}
    assert pending == {d1.isoformat(): "COMPLIANT", d2.isoformat(): "PENDING_DCR"}
    unseen = {r["doctor"] for r in _run(client, team.mr_a, "not_seen_doctor", rng).json()["rows"]}
    assert names[doc_unseen] in unseen and names[doc_seen] not in unseen
    leaves = _run(client, team.mr_a, "leave_report", rng).json()["rows"]
    assert [r["reason"] for r in leaves] == ["x"]  # overlapping leave only
    punch = {r["date"]: r["punch_out_status"] for r in _run(client, team.mr_a, "mr_daily_punching", rng).json()["rows"]}
    assert punch == {d1.isoformat(): "DONE", d2.isoformat(): "LATE"}
    assert ist_today() > d2
