"""Phase 3 reports: Planned vs Actual, Coverage (MR Wise Visit Detail), Field Force Health, Visit List, footers."""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit
from seed import seed_report_definitions
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _make, team  # noqa: F401
from tests.test_tour_plan_reports import _all_rows, _code, _fy_code, _run
from tests.test_tour_plan_v2 import API, _day, _submitted_mr_plan


@pytest.fixture(autouse=True)
def _seed_report_catalog(db_session: Session) -> None:
    seed_report_definitions.run(db_session)
    db_session.commit()


def _visit(user_id: int, day: str, doctor_id: int, vid: int, **extra) -> None:
    with TestingSessionLocal() as db:
        db.add(DcrVisit(
            id=vid, user_id=user_id, dcr_date=dt.date.fromisoformat(day), customer_type="DOCTOR", doctor_id=doctor_id,
            call_time=dt.datetime.utcnow(), status=extra.pop("status", "SUBMITTED"), **extra,
        ))
        db.commit()


def _filters(year: int, month: int) -> dict:
    return {"month": str(month), "financial_year": _fy_code(year, month)}


def _by_employee_rows(res, key="employee") -> dict:
    assert res.status_code == 200, res.text
    return {r[key]: r for r in res.json()["rows"]}


def test_catalog_has_the_new_reports_and_retires_the_old_ones(client: TestClient, team: Team) -> None:
    res = client.get("/api/v1/reports?page_size=100", headers=team.admin)
    assert res.status_code == 200, res.text
    keys = {r["key"] for r in res.json()["items"]}
    assert {"planned_vs_actual", "field_force_health", "visit_list", "mr_wise_visit_detail"} <= keys
    assert not keys & {"promotional_call", "mr_wise_details"}


def test_every_report_run_carries_a_footer_saying_what_is_counted(client: TestClient, team: Team) -> None:
    year, month, _, _ = _submitted_mr_plan(client, team)
    for key in ("planned_vs_actual", "mr_wise_visit_detail", "field_force_health", "tour_plan_status"):
        res = _run(client, team.admin, key, _filters(year, month))
        assert res.status_code == 200, (key, res.text)
        assert res.json()["meta"]["footer"], key
    assert "inactive" in _run(client, team.admin, "mr_wise_visit_detail", _filters(year, month)).json()["meta"]["footer"]


def test_planned_vs_actual_uses_approved_plans_and_visit_tags(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    doc = _make(client, team.mr_a, "DOCTOR")
    day1, day2 = _day(year, month, 1), _day(year, month, 2)
    # Visits exist but the plan is only SUBMITTED: the plan side is empty, the visit still shows
    _visit(team.id_a, day1, doc, 9101, is_off_plan=False)
    rows = _run(client, team.admin, "planned_vs_actual", _filters(year, month)).json()["rows"]
    assert [(r["date"], r["day_type"], r["visits"], r["result"]) for r in rows] == [(day1, "-", 1, "No Approved Plan")]

    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a, json={"remarks": "ok"}).status_code == 200
    _visit(team.id_a, day2, doc, 9102, is_off_plan=True, off_plan_reason="TOUR_AREA_MISMATCH")
    _visit(team.id_a, day2, doc, 9103)  # recorded before tagging
    _visit(team.id_a, day2, doc, 9104, status="REJECTED")  # not counted
    res = _run(client, team.admin, "planned_vs_actual", _filters(year, month))
    rows = {r["date"]: r for r in res.json()["rows"]}
    assert rows[day1]["on_plan"] == 1 and rows[day1]["result"] == "As Planned" and rows[day1]["planned_areas"] != "-"
    assert rows[day2]["visits"] == 2 and rows[day2]["off_plan"] == 1 and rows[day2]["not_tagged"] == 1
    assert rows[day2]["result"] == "Off Plan"
    assert res.json()["summary"]["off_plan_visits"] == 1


def test_planned_vs_actual_is_scoped_and_closed_to_mrs(client: TestClient, team: Team) -> None:
    year, month, _, _ = _submitted_mr_plan(client, team)
    doc = _make(client, team.mr_a, "DOCTOR")
    _visit(team.id_a, _day(year, month, 1), doc, 9111)
    assert _run(client, team.mr_a, "planned_vs_actual", _filters(year, month)).status_code == 403
    assert len(_run(client, team.mgr_a, "planned_vs_actual", _filters(year, month)).json()["rows"]) == 1
    assert _run(client, team.mgr_b, "planned_vs_actual", _filters(year, month)).json()["total"] == 0


def test_coverage_counts_assigned_against_seen_and_skips_inactive_customers(client: TestClient, team: Team) -> None:
    year, month, _, _ = _submitted_mr_plan(client, team)
    seen, missed, gone = (_make(client, team.mr_a, "DOCTOR") for _ in range(3))
    _make(client, team.mr_a, "CHEMIST")
    from app.modules.customers.models import Doctor
    with TestingSessionLocal() as db:
        db.get(Doctor, gone).is_active = False  # inactive customers are not counted
        db.commit()
    _visit(team.id_a, _day(year, month, 1), seen, 9121)
    _visit(team.id_a, _day(year, month, 2), seen, 9122)
    _visit(team.id_a, _day(year, month, 2), missed, 9123, status="DRAFT")  # drafts do not count
    code = _code(client, team.admin, team.id_a)
    row = next(r for r in _all_rows(client, team.mgr_a, "mr_wise_visit_detail", _filters(year, month))
               if r["emp_code"] == code)
    assert row["doctors_seen"] == 1 and row["chemists_assigned"] == 1 and row["chemists_seen"] == 0
    assert row["assigned"] == 3 and row["seen"] == 1 and row["missed"] == 2 and row["coverage"] == "33.3%"


def test_field_force_health_rows(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    doc = _make(client, team.mr_a, "DOCTOR")
    _visit(team.id_a, _day(year, month, 1), doc, 9131, is_off_plan=True, off_plan_reason="NO_APPROVED_PLAN")
    _visit(team.id_a, _day(year, month, 1), doc, 9132, is_off_plan=False)
    code = _code(client, team.admin, team.id_a)
    row = next(r for r in _all_rows(client, team.admin, "field_force_health", _filters(year, month))
               if r["emp_code"] == code)
    assert row["plan_status"] == "Pending Approval" and row["visit_days"] == 1
    assert row["off_plan"] == 1 and row["off_plan_share"] == "50.0%" and row["refused"] == 0
    assert _run(client, team.mr_a, "field_force_health", _filters(year, month)).status_code == 403


def test_visit_list_keeps_the_plain_visit_listing_and_hides_deleted_visits(client: TestClient, team: Team) -> None:
    year, month, _, _ = _submitted_mr_plan(client, team)
    doc = _make(client, team.mr_a, "DOCTOR")
    _visit(team.id_a, _day(year, month, 1), doc, 9141)
    _visit(team.id_a, _day(year, month, 1), doc, 9142, deleted_at=dt.datetime.utcnow())
    res = _run(client, team.admin, "visit_list", {**_filters(year, month), "employees": [str(team.id_a)]})
    assert res.status_code == 200, res.text
    assert [r["status"] for r in res.json()["rows"]] == ["SUBMITTED"]


def test_exports_print_the_footer(client: TestClient, team: Team) -> None:
    import io

    from openpyxl import load_workbook

    year, month, _, _ = _submitted_mr_plan(client, team)
    url = "/api/v1/reports/mr_wise_visit_detail/export"
    body = {"filters": _filters(year, month)}
    xlsx = client.post(f"{url}?format=xlsx", headers=team.admin, json=body)
    assert xlsx.status_code == 200, xlsx.text
    cells = [c.value for ws in load_workbook(io.BytesIO(xlsx.content)).worksheets for row in ws.iter_rows() for c in row]
    assert any(isinstance(v, str) and "inactive or deleted customers are not counted" in v for v in cells)
    pdf = client.post(f"{url}?format=pdf", headers=team.admin, json=body)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
