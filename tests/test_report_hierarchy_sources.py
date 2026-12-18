"""Reports take hierarchy from Manager-MR links and areas from employee_area_assignments (not old territories)."""

# ruff: noqa: F811
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.masters.models import Area
from seed import seed_report_definitions
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, team  # noqa: F401
from tests.test_rbac_policy import _assign
from tests.test_tour_plan_reports import _all_rows, _code
from tests.test_tour_plan_v2 import _areas, _give


@pytest.fixture(autouse=True)
def _seed_report_catalog(db_session: Session) -> None:
    seed_report_definitions.run(db_session)
    db_session.commit()


def _by_code(rows: list[dict], key: str) -> dict[str, dict]:
    return {r[key]: r for r in rows}


def _area_name(area_id: int) -> str:
    with TestingSessionLocal() as db:
        return db.get(Area, area_id).name


def test_route_master_uses_area_assignments_and_manager_links(client: TestClient, team: Team) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    code_a, code_b = _code(client, team.admin, team.id_a), _code(client, team.admin, team.id_b)
    mgr_a = client.get(f"/api/v1/users/{team.id_mgr_a}", headers=team.admin).json()["full_name"]

    rows = _by_code(_all_rows(client, team.admin, "route_master", {}), "emp_code")
    assert rows[code_a]["total_areas"] == 2 and _area_name(a1) in rows[code_a]["route_areas"]
    assert rows[code_a]["total_cities"] == len({c.split("(")[-1] for c in rows[code_a]["route_areas"].split(", ")})
    assert rows[code_a]["manager"] == mgr_a
    assert rows[code_b]["total_areas"] == 0 and rows[code_b]["route_areas"] == ""

    mine = _all_rows(client, team.mr_a, "route_master", {})
    assert [r["emp_code"] for r in mine] == [code_a]  # an MR sees only themself
    assert code_a not in _by_code(_all_rows(client, team.mgr_b, "route_master", {}), "emp_code")

    _assign(client, team.admin, team.id_a, team.id_mgr_b)  # reassignment moves MR A to Manager B's team
    assert code_a in _by_code(_all_rows(client, team.mgr_b, "route_master", {}), "emp_code")
    assert code_a not in _by_code(_all_rows(client, team.mgr_a, "route_master", {}), "emp_code")


def test_territory_hierarchy_is_manager_mr_tree_with_areas(client: TestClient, team: Team) -> None:
    (a1,) = _areas(1)
    _give(client, team.admin, team.id_a, a1)
    code_a, code_c = _code(client, team.admin, team.id_a), _code(client, team.admin, team.id_c)
    mgr_a = client.get(f"/api/v1/users/{team.id_mgr_a}", headers=team.admin).json()["full_name"]

    rows = _by_code(_all_rows(client, team.admin, "territory_hierarchy_report", {"filter": "ALL"}), "code")
    assert rows[code_a]["manager"] == mgr_a and rows[code_a]["role"] == "MR"
    assert _area_name(a1) in rows[code_a]["territory"]
    assert rows[_code(client, team.admin, team.id_mgr_a)]["manager"] == "Admin"

    scoped = _by_code(_all_rows(client, team.mgr_a, "territory_hierarchy_report", {"filter": "ALL"}), "code")
    assert code_a in scoped and code_c not in scoped


def test_unassigned_mr_report_uses_customer_assignments(client: TestClient, team: Team) -> None:
    code_a = _code(client, team.admin, team.id_a)
    rows = _by_code(_all_rows(client, team.admin, "unassigned_mr_customer", {}), "emp_code")
    assert code_a in rows  # a new MR has no customers assigned
