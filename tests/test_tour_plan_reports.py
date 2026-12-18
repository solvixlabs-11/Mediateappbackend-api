"""Tour Plan Status and Tour Plan Report read the Monthly Tour Plan v2 tables, scoped by role."""

# ruff: noqa: F811
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.reports.definitions.tour_plan_status import resolve_plan_month
from app.modules.users.models import User
from seed import seed_report_definitions
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, team  # noqa: F401
from tests.test_tour_plan_v2 import API, _day, _submitted_mr_plan

RUN = "/api/v1/reports/{key}/run"


@pytest.fixture(autouse=True)
def _seed_report_catalog(db_session: Session) -> None:
    seed_report_definitions.run(db_session)
    db_session.commit()


def _fy_code(year: int, month: int) -> str:
    start = year if month >= 4 else year - 1
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def _run(client: TestClient, headers: dict, key: str, filters: dict):
    return client.post(RUN.format(key=key), headers=headers, json={"filters": filters, "page": 1, "page_size": 100})


def _all_rows(client: TestClient, headers: dict, key: str, filters: dict) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        res = client.post(RUN.format(key=key), headers=headers, json={"filters": filters, "page": page, "page_size": 100})
        assert res.status_code == 200, res.text
        body = res.json()
        rows += body["rows"]
        if not body["rows"] or len(rows) >= body["total"]:
            return rows
        page += 1


def _status_rows(client: TestClient, headers: dict, year: int, month: int) -> dict[str, dict]:
    filters = {"month": str(month), "financial_year": _fy_code(year, month)}
    return {r["emp_code"]: r for r in _all_rows(client, headers, "tour_plan_status", filters)}


def _code(client: TestClient, admin: dict, user_id: int) -> str:
    """The employee code as the report shows it: registration code, else EMP-0000."""
    with TestingSessionLocal() as db:
        user = db.get(User, user_id)
        return user.registration_code or user.employee_code


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({"month": "4", "financial_year": "2627"}, (2026, 4)),
        ({"month": "1", "financial_year": "2627"}, (2027, 1)),
        ({"month": "3", "financial_year": "2026-2027"}, (2027, 3)),
        ({"month": "12", "financial_year": "2026-27"}, (2026, 12)),
        ({"month": "11", "year": 2026}, (2026, 11)),
        ({"month": "MAR", "financial_year": "2526"}, (2026, 3)),
    ],
)
def test_plan_month_comes_from_month_and_financial_year(filters: dict, expected: tuple[int, int]) -> None:
    assert resolve_plan_month(filters) == expected


def test_status_report_reads_v2_plans_and_lists_employees_without_a_plan(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    rows = _status_rows(client, team.admin, year, month)
    a, b = _code(client, team.admin, team.id_a), _code(client, team.admin, team.id_b)
    assert rows[a]["plan_status"] == "Pending Approval"
    assert rows[a]["planned_days"] == 2 and rows[a]["working_days"] == 2
    assert rows[b]["plan_status"] == "Not Entered"
    assert rows[a]["manager"]  # from the active Manager-MR link

    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a, json={"remarks": "ok"}).status_code == 200
    rows = _status_rows(client, team.admin, year, month)
    assert rows[a]["plan_status"] == "Approved" and rows[a]["remarks"] == "ok" and rows[a]["decided_by"]

    other_year, other_month = (year, month - 1) if month > 1 else (year - 1, 12)
    assert _status_rows(client, team.admin, other_year, other_month)[a]["plan_status"] == "Not Entered"


def test_status_report_is_scoped_to_the_managers_team(client: TestClient, team: Team) -> None:
    year, month, _, _ = _submitted_mr_plan(client, team)
    rows = _status_rows(client, team.mgr_a, year, month)
    codes = set(rows)
    assert _code(client, team.admin, team.id_a) in codes and _code(client, team.admin, team.id_b) in codes
    assert _code(client, team.admin, team.id_c) not in codes  # another Manager's MR
    assert _run(client, team.mr_a, "tour_plan_status",
                {"month": str(month), "financial_year": _fy_code(year, month)}).status_code == 403


def test_status_report_rejects_a_missing_financial_year(client: TestClient, team: Team) -> None:
    assert _run(client, team.admin, "tour_plan_status", {"month": "5", "financial_year": "x"}).status_code in (400, 422)


def test_tour_plan_report_lists_each_planned_date_and_mr_sees_only_own(client: TestClient, team: Team) -> None:
    year, month, _, areas = _submitted_mr_plan(client, team)
    rng = {"date_range": {"from": _day(year, month, 1), "to": _day(year, month, 28)}}

    res = _run(client, team.mr_a, "tour_plan_report", rng)
    assert res.status_code == 200, res.text
    all_rows = res.json()["rows"]
    rows = [r for r in all_rows if r["employee"]]
    assert [r["date"][:2] for r in rows] == ["01", "02"]
    assert all(r["plan_status"] == "Pending Approval" and r["type"] == "SCHEDULED" and r["area"] for r in rows)
    assert len(all_rows) == 28 and all(r["type"] == "" for r in all_rows if not r["employee"])  # blank calendar rows
    assert [c["label"] for c in res.json()["columns"]][:10] == [
        "DATE", "TYPE", "EMP. NAME", "SRC. NAME", "CITY", "AREAS", "WORKING WITH", "DEVIATED SRC", "DEVIATED CITY",
        "DEVIATED AREA"]

    def planned(headers: dict) -> list[dict]:
        return [r for r in _run(client, headers, "tour_plan_report", rng).json()["rows"] if r["employee"]]

    assert planned(team.mr_b) == []  # not MR A's dates
    assert len(planned(team.mgr_a)) == 2
    assert planned(team.mgr_b) == []  # different team


def test_tour_plan_report_lists_every_area_and_working_with_person_of_a_day(client: TestClient, team: Team) -> None:
    from app.modules.masters.models import Area
    from tests.conftest import TestingSessionLocal
    from tests.test_tour_plan_v2 import _areas, _give, _next_month, _save

    year, month = _next_month()
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    res = _save(client, team.mr_a, year, month, [
        {"work_date": _day(year, month, 1), "day_type": "WORKING", "area_ids": [a1, a2],
         "working_with_user_ids": [team.id_mgr_a, team.id_b]},
        {"work_date": _day(year, month, 2), "day_type": "LEAVE"},
    ])
    assert res.status_code == 200, res.text
    rows = _run(client, team.mr_a, "tour_plan_report",
                {"date_range": {"from": _day(year, month, 1), "to": _day(year, month, 28)}}).json()["rows"]
    rows = [r for r in rows if r["employee"]]
    with TestingSessionLocal() as db:
        names = {a.id: a.name for a in db.query(Area).filter(Area.id.in_([a1, a2]))}
    first, second = rows
    assert first["area"] == f"{names[a1]}, {names[a2]}"
    assert first["working_with"].count(",") == 1  # both people are listed
    assert second["type"] == "LEAVE" and second["area"] == "" and second["working_with"] == ""
