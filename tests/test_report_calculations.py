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
from app.modules.tourplan.calendar_rules import holidays_for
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


def _backdate_assignments(db, *doctor_ids: int) -> None:
    """Customer assignments are created 'now'; move them back so earlier test visits count as listed."""
    from app.modules.customers.models import CustomerAssignment

    for a in db.query(CustomerAssignment).filter(CustomerAssignment.doctor_id.in_(doctor_ids)):
        a.assigned_at = dt.datetime(YEAR - 1, 1, 1, tzinfo=dt.UTC)
    db.flush()


def _run(client: TestClient, headers: dict, key: str, filters: dict):
    return client.post(f"{API}/{key}/run", headers=headers, json={"filters": filters, "page_size": 100})


def test_attendance_report_counts_the_month_from_real_calendar(client: TestClient, team: Team) -> None:
    """ERP layout: Sundays are ordinary days; a day with calls is a reporting day, else L / H / MTG / N."""
    days = [dt.date(YEAR, MONTH, d) for d in range(1, calendar.monthrange(YEAR, MONTH)[1] + 1)]
    doc = _make(client, team.mr_a, "DOCTOR")
    other = _make(client, team.mr_b, "DOCTOR")  # MR B's doctor: a non-listed doctor for MR A
    with TestingSessionLocal() as db:
        _backdate_assignments(db, doc, other)
        hols = set(holidays_for(db, team.id_a, YEAR, MONTH))
        free = [d for d in days if d not in hols]
        rep1, rep2, leave_day = free[2], free[5], free[8]
        db.add(_visit_row(team.id_a, doc, rep1))
        db.add(_visit_row(team.id_a, doc, rep1, hour_utc=6))
        db.add(_visit_row(team.id_a, doc, rep2))
        db.add(_visit_row(team.id_a, other, rep2, hour_utc=6))
        db.add(_visit_row(team.id_a, doc, rep2, hour_utc=7, deleted_at=dt.datetime.utcnow()))  # deleted: not counted
        db.add(LeaveRequest(user_id=team.id_a, leave_type="CASUAL", start_date=leave_day, end_date=leave_day,
                            days_count=1, reason="x", status="APPROVED"))
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, MONTH - 1, 30)))  # outside the month: not counted
        db.commit()
    res = _run(client, team.mr_a, "mr_attendance", {"month": str(MONTH), "year": str(YEAR)})
    assert res.status_code == 200, res.text
    body = res.json()
    labels = [c["label"] for c in body["columns"]]
    assert labels[:11] == ["UserName", "TerritoryName", "TerritoryCode", "WorkingDays", "Holidays", "ReportingDays",
                           "Leave", "LastReportingDays", "NonReportingDays", "Presence", "Meeting"]
    assert labels[11:] == [d.strftime("%d_%m_%Y") for d in days]
    assert body["meta"]["sub_header"][f"d{days[0].day:02d}"] == days[0].strftime("%A").upper()
    row = body["rows"][0]
    # the doctor was created by MR A, so it is assigned to them (listed): "D"
    assert row[f"d{rep1.day:02d}"] == "2 D, " and row[f"d{rep2.day:02d}"] == "1 D, 1 NDV, "
    assert row[f"d{leave_day.day:02d}"] == "1 L, "
    assert (row["reporting_days"], row["leave"], row["holidays"]) == (2, 1, len(hols))
    assert row["working_days"] == len(days) - len(hols) - 1
    assert row["non_reporting_days"] == row["working_days"] - 2
    assert row["presence"] == 2 and row["last_reporting_day"] == rep2.day
    assert sum(1 for d in days if row[f"d{d.day:02d}"] == "N") == row["non_reporting_days"]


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


def test_doctor_quarters_and_doctor_type_wise_are_real(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        d = db.get(Doctor, doc)
        d.specialization = "ZZ Test Speciality"
        _backdate_assignments(db, doc)
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 2, 3), hour_utc=3))
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 8, 3), hour_utc=12))
        db.add(_visit_row(team.id_a, doc, dt.date(YEAR, 8, 4), hour_utc=12, deleted_at=dt.datetime.utcnow()))
        db.commit()
    year = {"year": str(YEAR)}
    yearly = {r["doctor"]: r for r in _run(client, team.mgr_a, "doctor_yearly_summary", year).json()["rows"]}
    row = next(r for r in yearly.values() if r["annual_total"])
    assert (row["q1"], row["q2"], row["q3"], row["q4"], row["annual_total"]) == (1, 0, 1, 0, 2)
    rng = {"date_range": {"from": f"{YEAR}-08-01", "to": f"{YEAR}-08-31"}}
    body = _run(client, team.mgr_a, "doctor_type_wise", rng).json()
    assert [c["label"] for c in body["columns"]] == ["DocType", "TotalDocVisits", "TotalNewDocVisits"]
    mine = next(r for r in body["rows"] if r["doc_type"] == "ZZ Test Speciality")  # not in the master: own row
    assert (mine["total_doc_visits"], mine["total_new_doc_visits"]) == (1, 0)  # deleted visit not counted
    assert body["meta"]["total_row"]["total_doc_visits"] == 1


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
    rows = _run(client, team.mr_a, "mr_daily_punching", rng).json()["rows"]
    punch = {r["punched_in"][:10]: r["punch_out_status"] for r in rows if r["punched_in"]}
    assert punch == {d1.strftime("%d-%m-%Y"): "DONE", d2.strftime("%d-%m-%Y"): "LATE"}
    assert [r["punched_in"][:10] for r in rows if r["punched_in"]] == [d2.strftime("%d-%m-%Y"), d1.strftime("%d-%m-%Y")]
    missing = [r["not_punched_in_date"] for r in rows if r["not_punched_in_date"]]
    assert len(missing) == 16 - 2 and d1.strftime("%d-%m-%Y") not in missing  # 15-30 Nov minus the 2 punch days
    assert rows[0]["time_spent"] and int(rows[0]["time_spent"].split(":")[0]) >= 24  # next-day punch-out
    assert ist_today() > d2
