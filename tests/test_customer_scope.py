"""Who sees which doctors: own territories + own additions (MR), team (Manager), everything (Admin).

Covers the customer lists, open-by-id, nearby and the doctor/chemist reports, which must all follow one rule.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from tests.test_rbac_policy import _assign
from tests.test_security_phase1 import _create_user

SPOT = {"latitude": 21.1702, "longitude": 72.8311}


@dataclass
class World:
    admin: dict[str, str]
    mr_x: dict[str, str]  # territory X, team of mgr
    mr_y: dict[str, str]  # territory Y
    mr_none: dict[str, str]  # no territory
    mgr: dict[str, str]
    doc_x: int
    doc_y: int


def _territory(client: TestClient, admin: dict[str, str]) -> int:
    tag = uuid.uuid4().hex[:6].upper()
    res = client.post("/api/v1/territories", headers=admin, json={"name": f"Scope {tag}", "code": f"SC_{tag}", "headquarters": "Surat"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _give(client: TestClient, admin: dict[str, str], territory_id: int, user_id: int) -> None:
    res = client.post(f"/api/v1/territories/{territory_id}/assign", headers=admin, json={"user_id": user_id})
    assert res.status_code == 200, res.text


def _doctor(client: TestClient, headers: dict[str, str], territory_id: int | None) -> int:
    body = {"full_name": f"Dr Scope {uuid.uuid4().hex[:8]}", **SPOT}
    if territory_id is not None:
        body["territory_id"] = territory_id
    res = client.post("/api/v1/customers/doctors", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _listed(client: TestClient, headers: dict[str, str]) -> set[int]:
    ids: set[int] = set()
    skip = 0
    while True:  # the API caps one page at 100 rows
        res = client.get("/api/v1/customers/doctors", headers=headers, params={"limit": 100, "skip": skip})
        assert res.status_code == 200, res.text
        page = res.json()
        ids |= {d["id"] for d in page}
        if len(page) < 100:
            return ids
        skip += 100


def _code(client: TestClient, admin: dict[str, str], doctor_id: int) -> str:
    return client.get(f"/api/v1/customers/doctors/{doctor_id}", headers=admin).json()["code"]


@pytest.fixture
def world(client: TestClient, admin_headers: dict[str, str]) -> World:
    mr_x_id, _, mr_x = _create_user(client, admin_headers, "MR")
    mr_y_id, _, mr_y = _create_user(client, admin_headers, "MR")
    _, _, mr_none = _create_user(client, admin_headers, "MR")
    mgr_id, _, mgr = _create_user(client, admin_headers, "MANAGER")
    _assign(client, admin_headers, mr_x_id, mgr_id)
    tx, ty = _territory(client, admin_headers), _territory(client, admin_headers)
    _give(client, admin_headers, tx, mr_x_id)
    _give(client, admin_headers, ty, mr_y_id)
    return World(
        admin=admin_headers, mr_x=mr_x, mr_y=mr_y, mr_none=mr_none, mgr=mgr,
        doc_x=_doctor(client, admin_headers, tx), doc_y=_doctor(client, admin_headers, ty),
    )


def test_mr_sees_only_own_territory(client: TestClient, world: World) -> None:
    seen_x, seen_y = _listed(client, world.mr_x), _listed(client, world.mr_y)
    assert world.doc_x in seen_x and world.doc_y not in seen_x
    assert world.doc_y in seen_y and world.doc_x not in seen_y
    assert client.get(f"/api/v1/customers/doctors/{world.doc_y}", headers=world.mr_x).status_code == 403


def test_mr_without_territory_sees_only_own_additions_not_the_company(client: TestClient, world: World) -> None:
    seen = _listed(client, world.mr_none)
    assert world.doc_x not in seen and world.doc_y not in seen
    assert client.get(f"/api/v1/customers/doctors/{world.doc_x}", headers=world.mr_none).status_code == 403
    own = _doctor(client, world.mr_none, None)
    assert own in _listed(client, world.mr_none)
    assert client.get(f"/api/v1/customers/doctors/{own}", headers=world.mr_none).status_code == 200
    assert own not in _listed(client, world.mr_x)  # another MR does not see it


def test_manager_sees_team_territory_only(client: TestClient, world: World) -> None:
    seen = _listed(client, world.mgr)
    assert world.doc_x in seen and world.doc_y not in seen
    assert world.doc_x in _listed(client, world.admin) and world.doc_y in _listed(client, world.admin)


def test_nearby_follows_the_same_rule(client: TestClient, world: World) -> None:
    res = client.get("/api/v1/customers/nearby", headers=world.mr_none, params={**SPOT, "radius_meters": 5000})
    assert res.status_code == 200, res.text
    ids = {i["id"] for i in res.json() if i["customer_type"] == "DOCTOR"}
    assert world.doc_x not in ids and world.doc_y not in ids


def test_doctor_reports_follow_the_same_rule(client: TestClient, world: World) -> None:
    # report definitions are not part of the base fixtures; load them so this test does not depend on test order
    from seed import seed_report_definitions
    from tests.conftest import TestingSessionLocal

    with TestingSessionLocal() as seed_session:
        seed_report_definitions.run(seed_session)
        seed_session.commit()
    code_x, code_y = _code(client, world.admin, world.doc_x), _code(client, world.admin, world.doc_y)
    for key in ("doctor_list", "not_seen_doctor"):
        # not_seen_doctor requires a From-To date range
        filters = {"date_range": {"from": "2026-11-01", "to": "2026-11-30"}} if key == "not_seen_doctor" else {}
        for headers, visible, hidden in ((world.mr_x, code_x, code_y), (world.mr_y, code_y, code_x)):
            res = client.post(f"/api/v1/reports/{key}/run", headers=headers, json={"filters": filters, "page_size": 100})
            assert res.status_code == 200, res.text
            text = str(res.json()["rows"])
            if key == "doctor_list":
                assert visible in text
            assert hidden not in text
    res = client.post("/api/v1/reports/doctor_list/run", headers=world.mr_none, json={"filters": {}, "page_size": 100})
    assert code_x not in str(res.json()["rows"]) and code_y not in str(res.json()["rows"])
