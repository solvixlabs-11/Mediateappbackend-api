"""The seven ERP-layout reports: role isolation, filter tampering, exports (Excel = PDF = screen), period handling,
large exports, server-side search / sort and the listed / missing rules."""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import io

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.modules.attendance.models import Attendance
from app.modules.customers.models import CustomerAssignment, Doctor
from app.modules.dcr.models import DcrVisit
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _make, team  # noqa: F401

API = "/api/v1/reports"
YEAR, MONTH = 2026, 11
RANGE = {"date_range": {"from": f"{YEAR}-{MONTH:02d}-01", "to": f"{YEAR}-{MONTH:02d}-30"}}
MONTHLY = {"month": MONTH, "year": YEAR}
REPORTS = {
    "mr_attendance": MONTHLY,
    "mr_daily_punching": RANGE,
    "doctor_chemist_call": RANGE,
    "doctor_monthly_summary": RANGE,
    "route_master": MONTHLY,
    "doctor_type_wise": RANGE,
    "tour_plan_report": RANGE,
}


@pytest.fixture(autouse=True)
def _catalog_rows() -> None:
    from seed import seed_report_definitions

    with TestingSessionLocal() as db:
        seed_report_definitions.run(db)
        db.commit()


def _run(client: TestClient, headers: dict, key: str, filters: dict, **extra):
    return client.post(f"{API}/{key}/run", headers=headers, json={"filters": filters, "page_size": 500, **extra})


def _export(client: TestClient, headers: dict, key: str, filters: dict, fmt: str):
    return client.post(f"{API}/{key}/export", params={"format": fmt}, headers=headers, json={"filters": filters})


def _visit(uid: int, doc: int, day: dt.date, hour: int = 5, **extra) -> DcrVisit:
    extra.setdefault("status", "SUBMITTED")
    return DcrVisit(user_id=uid, dcr_date=day, customer_type="DOCTOR", doctor_id=doc,
                    call_time=dt.datetime.combine(day, dt.time(hour, 0)), **extra)


def _backdate(db, *doctor_ids: int) -> None:
    for a in db.query(CustomerAssignment).filter(CustomerAssignment.doctor_id.in_(doctor_ids)):
        a.assigned_at = dt.datetime(YEAR - 1, 1, 1, tzinfo=dt.UTC)


def _names(client: TestClient, team: Team) -> dict[int, str]:
    return {i: client.get(f"/api/v1/users/{i}", headers=team.admin).json()["full_name"]
            for i in (team.id_a, team.id_b, team.id_c, team.id_mgr_a, team.id_mgr_b)}


# ------------------------------------------------------------------------------------------------ access
@pytest.mark.parametrize("key", list(REPORTS))
def test_every_role_can_open_all_seven(client: TestClient, team: Team, key: str) -> None:
    for headers in (team.admin, team.mgr_a, team.mr_a):
        res = _run(client, headers, key, REPORTS[key])
        assert res.status_code == 200, (key, res.text)


@pytest.mark.parametrize("key", list(REPORTS))
def test_mr_cannot_ask_for_another_employee(client: TestClient, team: Team, key: str) -> None:
    res = _run(client, team.mr_a, key, {**REPORTS[key], "employees": [team.id_b]})
    assert res.status_code == 403 and res.headers["X-Error-Code"] == "REPORT_SCOPE_DENIED"
    res = _export(client, team.mr_a, key, {**REPORTS[key], "employees": [team.id_b]}, "xlsx")
    assert res.status_code == 403


@pytest.mark.parametrize("key", list(REPORTS))
def test_manager_cannot_reach_another_team(client: TestClient, team: Team, key: str) -> None:
    res = _run(client, team.mgr_a, key, {**REPORTS[key], "employees": [team.id_c]})
    assert res.status_code == 403
    # the Manager / territory filters only narrow the caller's scope: naming the other Manager gives nothing of theirs
    names = _names(client, team)
    rows = _run(client, team.mgr_a, key, {**REPORTS[key], "managers": [team.id_mgr_b]}).json()["rows"]
    text = repr(rows)
    assert names[team.id_c] not in text or names[team.id_c] in (names[team.id_a], names[team.id_b])


def test_people_rows_follow_scope(client: TestClient, team: Team) -> None:
    def ids_seen(headers: dict) -> int:
        return len(_run(client, headers, "mr_attendance", MONTHLY).json()["rows"])

    assert ids_seen(team.mr_a) == 1  # only themself
    assert ids_seen(team.mgr_a) == 3  # themself + MR A + MR B
    mgr = _run(client, team.admin, "mr_attendance", {**MONTHLY, "managers": [team.id_mgr_a]}).json()["rows"]
    assert len(mgr) == 3  # Manager filter = the Manager and their current team
    picked = _run(client, team.admin, "mr_attendance", {**MONTHLY, "employees": [team.id_a, team.id_c]}).json()
    assert picked["total"] == 2


def test_manager_option_lists_only_themself(client: TestClient, team: Team) -> None:
    mine = client.get(f"{API}/options/managers", headers=team.mgr_a).json()["options"]
    assert [o["value"] for o in mine] == [team.id_mgr_a]
    assert client.get(f"{API}/options/managers", headers=team.mr_a).json()["options"] == []
    # The shared test DB holds many same-named managers from other tests and the list is capped, so look
    # each one up by employee code (the search also matches codes).
    for mgr_id in (team.id_mgr_a, team.id_mgr_b):
        found = client.get(f"{API}/options/managers", params={"q": f"EMP-{mgr_id:04d}"},
                           headers=team.admin).json()["options"]
        assert mgr_id in {o["value"] for o in found}


# ------------------------------------------------------------------------------------------------ exports
@pytest.mark.parametrize("key", list(REPORTS))
def test_exports_hold_every_row_and_the_parameters_sheet(client: TestClient, team: Team, key: str) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        _backdate(db, doc)
        db.add(_visit(team.id_a, doc, dt.date(YEAR, MONTH, 3)))
        db.add(Attendance(user_id=team.id_a, date=dt.date(YEAR, MONTH, 3), status="PRESENT",
                          check_in_time=dt.datetime(YEAR, MONTH, 3, 4), check_out_time=dt.datetime(YEAR, MONTH, 3, 12)))
        db.commit()
    shown = _run(client, team.mgr_a, key, REPORTS[key]).json()
    xlsx = _export(client, team.mgr_a, key, REPORTS[key], "xlsx")
    assert xlsx.status_code == 200, xlsx.text
    wb = openpyxl.load_workbook(io.BytesIO(xlsx.content))
    assert wb.sheetnames == ["REPORT", "PARAMETERS & SUMMARY"]
    ws = wb["REPORT"]
    header = [c.value for c in ws[6]][: len(shown["columns"])]
    assert header == [c["label"] for c in shown["columns"]]
    first_data = 8 if shown["meta"].get("sub_header") else 7
    data_rows = list(ws.iter_rows(min_row=first_data, values_only=True))
    if shown["meta"].get("total_row"):
        assert data_rows[-1][0] in ("TOTAL", None, "") and "TOTAL" in [str(x) for x in data_rows[-1]]
        data_rows = data_rows[:-1]
    if shown["total"]:
        assert len(data_rows) == shown["total"]
    params = wb["PARAMETERS & SUMMARY"]
    labels = [c.value for c in params[1] if c.value]
    assert "DOWNLOADED ON" in labels
    pdf = _export(client, team.mgr_a, key, REPORTS[key], "pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_export_uses_the_selected_period(client: TestClient, team: Team) -> None:
    """Exports used to drop the period and return every date; they must hold exactly the rows on screen."""
    with TestingSessionLocal() as db:
        for day in (dt.date(YEAR, MONTH, 5), dt.date(YEAR, MONTH - 1, 5)):
            db.add(Attendance(user_id=team.id_a, date=day, status="PRESENT",
                              check_in_time=dt.datetime.combine(day, dt.time(4)),
                              check_out_time=dt.datetime.combine(day, dt.time(10))))
        db.commit()
    rng = {"date_range": {"from": f"{YEAR}-{MONTH:02d}-01", "to": f"{YEAR}-{MONTH:02d}-10"}, "type": "PUNCHED_IN"}
    shown = _run(client, team.mr_a, "mr_daily_punching", rng).json()
    assert shown["total"] == 1
    wb = openpyxl.load_workbook(io.BytesIO(_export(client, team.mr_a, "mr_daily_punching", rng, "xlsx").content))
    rows = [r for r in wb["REPORT"].iter_rows(min_row=7, values_only=True) if r[2]]
    assert len(rows) == 1 and rows[0][2].startswith(f"05-{MONTH:02d}-{YEAR}")


def test_large_call_export_keeps_every_row(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        for i in range(1500):
            db.add(_visit(team.id_a, doc, dt.date(YEAR, MONTH, 1 + i % 28), hour=3 + i % 10))
        db.commit()
    shown = _run(client, team.admin, "doctor_chemist_call", {**RANGE, "employees": [team.id_a]})
    assert shown.json()["total"] == 1500 and len(shown.json()["rows"]) == 500  # paged on screen
    wb = openpyxl.load_workbook(io.BytesIO(
        _export(client, team.admin, "doctor_chemist_call", {**RANGE, "employees": [team.id_a]}, "xlsx").content))
    assert sum(1 for r in wb["REPORT"].iter_rows(min_row=7, values_only=True) if r[0]) == 1500
    assert wb["PARAMETERS & SUMMARY"]["A2"].value == 1500  # TOTAL DOCTORS
    pdf = _export(client, team.admin, "doctor_chemist_call", {**RANGE, "employees": [team.id_a]}, "pdf")
    assert pdf.status_code == 200 and pdf.content.count(b"/Type /Page") > 10


# ------------------------------------------------------------------------------------------------ rules
def test_search_and_sort_run_over_all_rows(client: TestClient, team: Team) -> None:
    names = _names(client, team)
    body = _run(client, team.mgr_a, "mr_attendance", MONTHLY, search=names[team.id_b][:6],
                sort={"key": "user_name", "order": "desc"}).json()
    assert all(names[team.id_b][:6].lower() in r["user_name"].lower() for r in body["rows"])
    full = _run(client, team.mgr_a, "mr_attendance", MONTHLY, sort={"key": "user_name", "order": "desc"}).json()
    got = [r["user_name"].lower() for r in full["rows"]]
    assert got == sorted(got, reverse=True)


def test_call_report_details(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    chem = _make(client, team.mr_a, "CHEMIST")
    day = dt.date(YEAR, MONTH, 7)
    with TestingSessionLocal() as db:
        db.add(_visit(team.id_a, doc, day, joint_manager_id=team.id_mgr_a, visit_type="JOINT_WITH_MANAGER",
                      call_purpose="REGULAR", latitude=12.5, longitude=77.25, remarks="good"))
        db.add(DcrVisit(user_id=team.id_a, dcr_date=day, customer_type="CHEMIST", chemist_id=chem,
                        call_time=dt.datetime.combine(day, dt.time(6)), status="SUBMITTED"))
        db.add(_visit(team.id_a, doc, day, status="DRAFT"))  # drafts are not calls
        db.commit()
    body = _run(client, team.mr_a, "doctor_chemist_call", RANGE).json()
    rows = {r["type"]: r for r in body["rows"]}
    assert body["total"] == 2 and body["summary"]["total_doctors"] == 1 and body["summary"]["total_chemists"] == 1
    names = _names(client, team)
    d, c = rows["DOCTOR"], rows["CHEMIST"]
    assert d["work_with"].startswith(names[team.id_mgr_a]) and d["remarks"] == "good"
    assert d["visit_types"] == "REGULAR CALL / JOINT WITH MANAGER" and d["address"] == "GPS 12.500000, 77.250000"
    assert d["image_url"] == "No Image Found" and d["visit_date"].startswith(f"07-{MONTH:02d}-{YEAR}")
    assert c["hospital_name"] == "NA" and c["hospital_category"] == "NA" and c["speciality"] == ""


def test_listed_follows_the_assignment_at_call_time(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")  # assigned to MR A "now"
    with TestingSessionLocal() as db:
        db.get(Doctor, doc).specialization = "ZZ Listed Rule"
        db.add(_visit(team.id_a, doc, dt.date(YEAR, MONTH, 4)))  # before the assignment existed: non-listed
        db.add(_visit(team.id_b, doc, dt.date(YEAR, MONTH, 4)))  # someone else's doctor: non-listed
        db.commit()
    rows = _run(client, team.mgr_a, "doctor_type_wise", RANGE).json()["rows"]
    row = next(r for r in rows if r["doc_type"] == "ZZ Listed Rule")
    assert (row["total_doc_visits"], row["total_new_doc_visits"]) == (0, 2)
    with TestingSessionLocal() as db:
        _backdate(db, doc)
        db.commit()
    row = next(r for r in _run(client, team.mgr_a, "doctor_type_wise", RANGE).json()["rows"]
               if r["doc_type"] == "ZZ Listed Rule")
    assert (row["total_doc_visits"], row["total_new_doc_visits"]) == (1, 1)


def test_doctor_monthly_summary_months_and_dates(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        _backdate(db, doc)
        db.add(_visit(team.id_a, doc, dt.date(YEAR, 10, 20)))
        db.add(_visit(team.id_a, doc, dt.date(YEAR, 11, 2)))
        db.add(_visit(team.id_a, doc, dt.date(YEAR, 11, 9)))
        db.commit()
    rng = {"date_range": {"from": f"{YEAR}-10-01", "to": f"{YEAR}-11-30"}}
    body = _run(client, team.mr_a, "doctor_monthly_summary", rng).json()
    labels = [c["label"] for c in body["columns"]]
    assert labels[-4:] == ["NO OF VISITED OCT", "OCT", "NO OF VISITED NOV", "NOV"]
    row = body["rows"][0]
    assert (row[f"n_{YEAR}_10"], row[f"n_{YEAR}_11"]) == (1, 2)
    assert row[f"v_{YEAR}_11"] == f"02-11-{YEAR}, 09-11-{YEAR}"
    assert row["division"] == "" and row["doctor_type"] == ""
    assert body["meta"]["total_row"][f"n_{YEAR}_11"] == 2


def test_route_master_counts_missing_customers(client: TestClient, team: Team) -> None:
    from tests.test_tour_plan_v2 import _areas, _give

    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1)
    on_route = _make(client, team.mr_a, "DOCTOR")
    off_route = _make(client, team.mr_a, "DOCTOR")
    with TestingSessionLocal() as db:
        db.get(Doctor, on_route).area_id = a1
        db.get(Doctor, off_route).area_id = a2
        db.commit()
    today = dt.date.today()
    body = _run(client, team.mr_a, "route_master", {"month": today.month, "year": today.year}).json()
    row = body["rows"][0]
    assert (row["total_areas"], row["total_cities"]) == (1, 1)
    assert (row["total_doctors"], row["missing_doctors"]) == (2, 1)
    total = body["meta"]["total_row"]
    assert total["designation"] == "TOTAL" and total["total_doctors"] == 2
