"""Strict creator-only customer isolation (business rule, Option B).

* An MR sees and uses only the doctors, chemists and stockists that MR created. Team, area, territory or
  reporting-line membership never grants access to another MR's customers.
* A Manager sees only customers created by themselves and by their *currently* assigned MRs.
* Admin sees everything.
* Out-of-scope access is 403 (never silently empty) for ids, visits, plans and follow-ups; an inactive customer
  is 409 for a *new* visit/plan/follow-up; a deleted or missing one is 404.
* Historical records are never rewritten: a visit already stored stays readable by its owner and by the people
  who may see that owner's records.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from app.core.timezone import ist_today
from app.modules.customers.models import Doctor
from app.modules.dcr.models import DcrVisit
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import TerritoryMaster
from tests.conftest import TestingSessionLocal
from tests.legacy_tours import legacy_tour
from tests.test_customer_scope import SPOT, _give, _territory
from tests.test_rbac_policy import _assign
from tests.test_security_phase1 import _create_user

TODAY = ist_today().isoformat()
TOMORROW = (ist_today() + dt.timedelta(days=1)).isoformat()

TYPES = {
    "DOCTOR": ("doctors", "doctor_id", {"full_name": "Dr Iso"}),
    "CHEMIST": ("chemists", "chemist_id", {"shop_name": "Iso Chemist"}),
    "STOCKIST": ("stockists", "stockist_id", {"agency_name": "Iso Stockist"}),
}


def _make(client: TestClient, headers: dict[str, str], ctype: str, **extra) -> int:
    path, _, base = TYPES[ctype]
    name_key = next(iter(base))
    body = {**base, name_key: f"{base[name_key]} {uuid.uuid4().hex[:6]}", **SPOT, **extra}
    res = client.post(f"/api/v1/customers/{path}", headers=headers, json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _open(client: TestClient, headers: dict[str, str], ctype: str, cid: int):
    return client.get(f"/api/v1/customers/{TYPES[ctype][0]}/{cid}", headers=headers)


def _listed(client: TestClient, headers: dict[str, str], ctype: str) -> set[int]:
    ids: set[int] = set()
    skip = 0
    while True:
        res = client.get(f"/api/v1/customers/{TYPES[ctype][0]}", headers=headers, params={"limit": 100, "skip": skip})
        assert res.status_code == 200, res.text
        page = res.json()
        ids |= {row["id"] for row in page}
        if len(page) < 100:
            return ids
        skip += 100


def _visit(client: TestClient, headers: dict[str, str], ctype: str, cid: int, **extra):
    body = {
        "dcr_date": TODAY, "customer_type": ctype, TYPES[ctype][1]: cid,
        "latitude": SPOT["latitude"], "longitude": SPOT["longitude"], "location_accuracy": 12.0,
        "client_uuid": uuid.uuid4().hex, **extra,
    }
    return client.post("/api/v1/dcr/visits", headers=headers, json=body)


def _plan(client: TestClient, headers: dict[str, str], ctype: str, cid: int):
    return client.post("/api/v1/dcr/plans", headers=headers, json={
        "plan_date": TOMORROW, "customer_type": ctype, TYPES[ctype][1]: cid,
    })


def _follow_up(client: TestClient, headers: dict[str, str], ctype: str, cid: int):
    return client.post("/api/v1/dcr/follow-ups", headers=headers, json={
        "customer_type": ctype, TYPES[ctype][1]: cid, "due_date": TOMORROW, "title": "Call back",
    })


@pytest.fixture(autouse=True)
def _remove_territory_masters_created_here():
    """The suite shares one database; leave the territory master list exactly as the seed made it."""
    with TestingSessionLocal() as db:
        before = {r.id for r in db.query(TerritoryMaster.id)}
    yield
    with TestingSessionLocal() as db:
        added = [r.id for r in db.query(TerritoryMaster.id) if r.id not in before]
        if added:
            db.query(EmployeeTerritoryMapping).filter(
                (EmployeeTerritoryMapping.territory_id.in_(added))
                | (EmployeeTerritoryMapping.parent_territory_id.in_(added))
                | (EmployeeTerritoryMapping.ref_territory_id.in_(added))
            ).delete(synchronize_session=False)
            db.query(TerritoryMaster).filter(TerritoryMaster.id.in_(added)).delete(synchronize_session=False)
            db.commit()


@dataclass
class Team:
    admin: dict[str, str]
    mr_a: dict[str, str]
    mr_b: dict[str, str]  # same manager as MR A
    mr_c: dict[str, str]  # a different manager's team
    mgr_a: dict[str, str]
    mgr_b: dict[str, str]
    id_a: int
    id_b: int
    id_c: int
    id_mgr_a: int
    id_mgr_b: int


@pytest.fixture
def team(client: TestClient, admin_headers: dict[str, str]) -> Team:
    id_a, _, mr_a = _create_user(client, admin_headers, "MR")
    id_b, _, mr_b = _create_user(client, admin_headers, "MR")
    id_c, _, mr_c = _create_user(client, admin_headers, "MR")
    id_ma, _, mgr_a = _create_user(client, admin_headers, "MANAGER")
    id_mb, _, mgr_b = _create_user(client, admin_headers, "MANAGER")
    _assign(client, admin_headers, id_a, id_ma)
    _assign(client, admin_headers, id_b, id_ma)
    _assign(client, admin_headers, id_c, id_mb)
    return Team(admin_headers, mr_a, mr_b, mr_c, mgr_a, mgr_b, id_a, id_b, id_c, id_ma, id_mb)


# ---------------------------------------------------------------- customer lists and ids
@pytest.mark.parametrize("ctype", list(TYPES))
def test_mr_cannot_open_or_list_another_mrs_customer_even_in_the_same_team(
    client: TestClient, team: Team, ctype: str
) -> None:
    owned_by_b = _make(client, team.mr_b, ctype)
    owned_by_a = _make(client, team.mr_a, ctype)
    assert _open(client, team.mr_a, ctype, owned_by_b).status_code == 403
    assert _open(client, team.mr_a, ctype, owned_by_a).status_code == 200
    assert owned_by_b not in _listed(client, team.mr_a, ctype)
    assert owned_by_a in _listed(client, team.mr_a, ctype)
    assert owned_by_a not in _listed(client, team.mr_b, ctype)


@pytest.mark.parametrize("ctype", list(TYPES))
def test_admin_created_customer_is_not_available_to_any_mr(client: TestClient, team: Team, ctype: str) -> None:
    cid = _make(client, team.admin, ctype)
    for mr in (team.mr_a, team.mr_b, team.mr_c):
        assert _open(client, mr, ctype, cid).status_code == 403
        assert cid not in _listed(client, mr, ctype)


@pytest.mark.parametrize("ctype", list(TYPES))
def test_territory_never_grants_an_mr_access(client: TestClient, team: Team, ctype: str) -> None:
    tid = _territory(client, team.admin)
    _give(client, team.admin, tid, team.id_a)
    _give(client, team.admin, tid, team.id_b)
    in_territory = _make(client, team.admin, ctype, territory_id=tid)
    by_b = _make(client, team.mr_b, ctype, territory_id=tid)  # B may use its own territory
    for cid in (in_territory, by_b):
        assert _open(client, team.mr_a, ctype, cid).status_code == 403
        assert cid not in _listed(client, team.mr_a, ctype)
    near = client.get("/api/v1/customers/nearby", headers=team.mr_a, params={**SPOT, "radius_meters": 5000})
    assert near.status_code == 200
    assert not {i["id"] for i in near.json() if i["customer_type"] == ctype} & {in_territory, by_b}


@pytest.mark.parametrize("ctype", list(TYPES))
def test_manager_sees_self_and_current_team_only(client: TestClient, team: Team, ctype: str) -> None:
    by_a, by_b, by_c = (_make(client, h, ctype) for h in (team.mr_a, team.mr_b, team.mr_c))
    own = _make(client, team.mgr_a, ctype)
    seen = _listed(client, team.mgr_a, ctype)
    assert {by_a, by_b, own} <= seen and by_c not in seen
    assert _open(client, team.mgr_a, ctype, by_a).status_code == 200
    assert _open(client, team.mgr_a, ctype, by_c).status_code == 403
    assert _open(client, team.mgr_b, ctype, by_a).status_code == 403
    assert _open(client, team.mgr_b, ctype, by_c).status_code == 200


@pytest.mark.parametrize("ctype", list(TYPES))
def test_admin_sees_every_customer(client: TestClient, team: Team, ctype: str) -> None:
    ids = {_make(client, h, ctype) for h in (team.mr_a, team.mr_c, team.mgr_b, team.admin)}
    assert ids <= _listed(client, team.admin, ctype)
    assert all(_open(client, team.admin, ctype, cid).status_code == 200 for cid in ids)


def test_mr_still_cannot_edit_or_delete_even_their_own_customer(client: TestClient, team: Team) -> None:
    cid = _make(client, team.mr_a, "DOCTOR")
    assert client.put(f"/api/v1/customers/doctors/{cid}", headers=team.mr_a, json={"full_name": "X"}).status_code == 403
    assert client.delete(f"/api/v1/customers/doctors/{cid}", headers=team.mr_a).status_code == 403


# ---------------------------------------------------------------- visits, plans, follow-ups
@pytest.mark.parametrize("ctype", list(TYPES))
def test_mr_cannot_visit_plan_or_follow_up_another_mrs_customer(client: TestClient, team: Team, ctype: str) -> None:
    foreign = _make(client, team.mr_b, ctype)
    assert _visit(client, team.mr_a, ctype, foreign).status_code == 403
    assert _plan(client, team.mr_a, ctype, foreign).status_code == 403
    assert _follow_up(client, team.mr_a, ctype, foreign).status_code == 403
    own = _make(client, team.mr_a, ctype)
    assert _visit(client, team.mr_a, ctype, own).status_code == 201
    assert _plan(client, team.mr_a, ctype, own).status_code == 201
    assert _follow_up(client, team.mr_a, ctype, own).status_code == 201


@pytest.mark.parametrize("ctype", list(TYPES))
def test_admin_created_and_territory_customers_cannot_be_used_by_an_mr(
    client: TestClient, team: Team, ctype: str
) -> None:
    tid = _territory(client, team.admin)
    _give(client, team.admin, tid, team.id_a)
    cid = _make(client, team.admin, ctype, territory_id=tid)
    assert _visit(client, team.mr_a, ctype, cid).status_code == 403
    assert _plan(client, team.mr_a, ctype, cid).status_code == 403
    assert _follow_up(client, team.mr_a, ctype, cid).status_code == 403
    assert client.get("/api/v1/dcr/last-visit", headers=team.mr_a,
                      params={"customer_type": ctype, "customer_id": cid}).status_code == 403


def test_manager_may_use_team_customers_but_not_another_teams(client: TestClient, team: Team) -> None:
    team_doc = _make(client, team.mr_a, "DOCTOR")
    other_doc = _make(client, team.mr_c, "DOCTOR")
    assert _visit(client, team.mgr_a, "DOCTOR", team_doc).status_code == 201
    assert _plan(client, team.mgr_a, "DOCTOR", team_doc).status_code == 201
    assert _visit(client, team.mgr_a, "DOCTOR", other_doc).status_code == 403
    assert _plan(client, team.mgr_a, "DOCTOR", other_doc).status_code == 403
    assert _follow_up(client, team.mgr_a, "DOCTOR", other_doc).status_code == 403


def test_admin_can_visit_plan_and_follow_up_any_customer(client: TestClient, team: Team) -> None:
    cid = _make(client, team.mr_a, "DOCTOR")
    assert _visit(client, team.admin, "DOCTOR", cid).status_code == 201
    assert _plan(client, team.admin, "DOCTOR", cid).status_code == 201
    assert _follow_up(client, team.admin, "DOCTOR", cid).status_code == 201


def test_last_visit_lookup_follows_the_same_rule(client: TestClient, team: Team) -> None:
    cid = _make(client, team.mr_b, "DOCTOR")
    url, q = "/api/v1/dcr/last-visit", {"customer_type": "DOCTOR", "customer_id": cid}
    assert client.get(url, headers=team.mr_a, params=q).status_code == 403
    assert client.get(url, headers=team.mr_b, params=q).status_code == 200


def test_customer_type_must_match_the_id_supplied(client: TestClient, team: Team) -> None:
    doc = _make(client, team.mr_a, "DOCTOR")
    chm = _make(client, team.mr_a, "CHEMIST")
    # a DOCTOR request that carries a chemist id, and a request with two ids, are both malformed
    bodies = {
        "/api/v1/dcr/visits": {"dcr_date": TODAY, **SPOT},
        "/api/v1/dcr/plans": {"plan_date": TOMORROW},
        "/api/v1/dcr/follow-ups": {"due_date": TOMORROW, "title": "x"},
    }
    for url, base in bodies.items():
        wrong = {**base, "customer_type": "DOCTOR", "chemist_id": chm}
        two = {**base, "customer_type": "DOCTOR", "doctor_id": doc, "chemist_id": chm}
        assert client.post(url, headers=team.mr_a, json=wrong).status_code == 422, url
        assert client.post(url, headers=team.mr_a, json=two).status_code == 422, url
        right = {**base, "customer_type": "DOCTOR", "doctor_id": doc}
        assert client.post(url, headers=team.mr_a, json=right).status_code == 201, url


# ---------------------------------------------------------------- inactive / deleted / missing
@pytest.mark.parametrize("make_request", [_visit, _plan, _follow_up])
def test_inactive_deleted_and_missing_customers(client: TestClient, team: Team, make_request) -> None:
    inactive = _make(client, team.mr_a, "DOCTOR")
    deleted = _make(client, team.mr_a, "DOCTOR")
    assert client.put(f"/api/v1/customers/doctors/{inactive}", headers=team.admin, json={"is_active": False}).status_code == 200
    assert client.delete(f"/api/v1/customers/doctors/{deleted}", headers=team.admin).status_code == 200
    assert make_request(client, team.mr_a, "DOCTOR", inactive).status_code == 409
    assert make_request(client, team.mr_a, "DOCTOR", deleted).status_code == 404
    assert make_request(client, team.mr_a, "DOCTOR", 99999999).status_code == 404
    # another MR learns nothing about an inactive customer: still 403 (not 409)
    assert make_request(client, team.mr_b, "DOCTOR", inactive).status_code == 403


# ---------------------------------------------------------------- follow-up ownership
def test_only_the_owner_or_admin_can_complete_a_follow_up(client: TestClient, team: Team) -> None:
    own = _make(client, team.mr_a, "DOCTOR")
    fu = _follow_up(client, team.mr_a, "DOCTOR", own).json()["id"]
    url = f"/api/v1/dcr/follow-ups/{fu}/complete"
    assert client.post(url, headers=team.mr_b).status_code == 403
    assert client.post(url, headers=team.mgr_b).status_code == 403
    assert client.post(url, headers=team.mr_a).status_code == 200
    fu2 = _follow_up(client, team.mr_a, "DOCTOR", own).json()["id"]
    assert client.post(f"/api/v1/dcr/follow-ups/{fu2}/complete", headers=team.admin).status_code == 200
    assert client.post("/api/v1/dcr/follow-ups/99999999/complete", headers=team.mr_a).status_code == 404


def test_a_follow_up_can_still_be_completed_after_its_customer_goes_inactive(client: TestClient, team: Team) -> None:
    own = _make(client, team.mr_a, "DOCTOR")
    fu = _follow_up(client, team.mr_a, "DOCTOR", own).json()["id"]
    client.put(f"/api/v1/customers/doctors/{own}", headers=team.admin, json={"is_active": False})
    assert client.post(f"/api/v1/dcr/follow-ups/{fu}/complete", headers=team.mr_a).status_code == 200


# ---------------------------------------------------------------- territory / area on create
def test_territory_must_exist_and_belong_to_the_creator(client: TestClient, team: Team) -> None:
    mine = _territory(client, team.admin)
    theirs = _territory(client, team.admin)
    _give(client, team.admin, mine, team.id_a)
    _give(client, team.admin, theirs, team.id_c)
    body = {"full_name": "Dr Terr", **SPOT}
    post = lambda h, **kw: client.post("/api/v1/customers/doctors", headers=h, json={**body, **kw})  # noqa: E731
    assert post(team.mr_a, territory_id=mine).status_code == 201
    assert post(team.mr_a, territory_id=theirs).status_code == 403  # another user's territory
    assert post(team.mgr_a, territory_id=theirs).status_code == 403  # a Manager has no wider right
    assert post(team.mr_a, territory_id=99999999).status_code == 422  # not a database error
    assert post(team.mr_a, area_id=99999999).status_code == 422
    assert post(team.admin, territory_id=theirs).status_code == 201  # Admin may use any real territory
    assert post(team.admin, territory_id=99999999).status_code == 422
    assert post(team.admin, area_id=99999999).status_code == 422
    assert post(team.mr_a).status_code == 201  # no territory is still fine


# ---------------------------------------------------------------- manager reassignment
def _assign_via_put(client: TestClient, admin: dict[str, str], mr_id: int, mgr_id: int) -> None:
    res = client.put(f"/api/v1/users/{mr_id}", headers=admin, json={"manager_id": mgr_id})
    assert res.status_code == 200, res.text


def _terr_master(code: str) -> int:
    with TestingSessionLocal() as db:
        row = db.query(TerritoryMaster).filter(TerritoryMaster.code == code).first()
        if row is None:
            row = TerritoryMaster(code=code, name=code)
            db.add(row)
            db.commit()
            db.refresh(row)
        return row.id


def _assign_via_hierarchy(client: TestClient, admin: dict[str, str], mr_id: int, mgr_id: int) -> None:
    url = "/api/v1/hierarchy/mappings"
    code = f"ISO{uuid.uuid4().hex[:6].upper()}"
    mgr_map = client.get(url, headers=admin, params={"employee_id": mgr_id}).json()["items"]
    if not mgr_map:
        assert client.post(url, headers=admin, json={"employee_id": mgr_id, "territory_id": _terr_master(code + "M")}).status_code == 201
    existing = client.get(url, headers=admin, params={"employee_id": mr_id}).json()["items"]
    body = {"employee_id": mr_id, "territory_id": _terr_master(code), "manager_id": mgr_id}
    if existing:
        res = client.put(f"{url}/{existing[0]['id']}", headers=admin, json=body)
    else:
        res = client.post(url, headers=admin, json=body)
    assert res.status_code in (200, 201), res.text


@pytest.mark.parametrize("move", [_assign, _assign_via_put, _assign_via_hierarchy])
def test_reassigned_mr_leaves_the_old_manager_and_joins_the_new(client: TestClient, team: Team, move) -> None:
    if move is _assign_via_hierarchy:  # hierarchy rows are needed before the first move
        _assign_via_hierarchy(client, team.admin, team.id_a, team.id_mgr_a)
    doc = _make(client, team.mr_a, "DOCTOR")
    visit_id = _visit(client, team.mr_a, "DOCTOR", doc).json()["id"]
    assert _open(client, team.mgr_a, "DOCTOR", doc).status_code == 200
    assert _open(client, team.mgr_b, "DOCTOR", doc).status_code == 403

    move(client, team.admin, team.id_a, team.id_mgr_b)

    assert _open(client, team.mgr_a, "DOCTOR", doc).status_code == 403
    assert doc not in _listed(client, team.mgr_a, "DOCTOR")
    assert _open(client, team.mgr_b, "DOCTOR", doc).status_code == 200
    # visits, attendance-style records and approvals follow the same link
    assert client.get("/api/v1/dcr/visits", headers=team.mgr_a, params={"user_id": team.id_a}).status_code == 403
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mgr_a).status_code in (403, 404)
    assert client.get("/api/v1/dcr/visits", headers=team.mgr_b, params={"user_id": team.id_a}).status_code == 200
    # the old manager cannot visit the MR's customer any more either
    assert _visit(client, team.mgr_a, "DOCTOR", doc).status_code == 403
    # history is kept for the people who may see it
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mr_a).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mgr_b).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.admin).status_code == 200


def test_old_manager_loses_the_reassigned_mrs_approvals(client: TestClient, team: Team) -> None:
    start = dt.date.today() + dt.timedelta(days=400 + team.id_a)
    tour = legacy_tour(client, team.mr_a, {  # an existing old tour still pending approval
        "title": "Iso tour", "start_date": start.isoformat(), "end_date": (start + dt.timedelta(days=1)).isoformat(),
    })
    assert tour.status_code == 201, tour.text
    req_id = tour.json()["approval_request_id"]
    inbox = lambda h: {r["id"] for r in client.get("/api/v1/approvals/inbox", headers=h).json()}  # noqa: E731
    assert req_id in inbox(team.mgr_a)
    _assign(client, team.admin, team.id_a, team.id_mgr_b)
    assert req_id not in inbox(team.mgr_a)
    assert req_id in inbox(team.mgr_b)  # the pending request is not lost, it moves with the MR
    assert client.get(f"/api/v1/approvals/{req_id}", headers=team.mgr_a).status_code in (403, 404)


# ---------------------------------------------------------------- history is never rewritten
def test_existing_visits_stay_readable_after_the_customer_becomes_out_of_scope(
    client: TestClient, team: Team
) -> None:
    """A visit stored before this rule (to a customer the MR did not create) keeps its row and stays readable."""
    admin_doc = _make(client, team.admin, "DOCTOR")
    with TestingSessionLocal() as db:
        visit = DcrVisit(
            user_id=team.id_a, dcr_date=ist_today(), customer_type="DOCTOR", doctor_id=admin_doc,
            call_time=dt.datetime.utcnow(), status="SUBMITTED",
        )
        db.add(visit)
        db.commit()
        visit_id = visit.id
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mr_a).status_code == 200
    listed = client.get("/api/v1/dcr/visits", headers=team.mr_a).json()
    assert visit_id in {v["id"] for v in listed}
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mgr_a).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.admin).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mr_b).status_code in (403, 404)
    with TestingSessionLocal() as db:
        assert db.get(Doctor, admin_doc) is not None  # the customer row was not touched


def test_existing_plans_and_follow_ups_stay_listed_for_their_owner(client: TestClient, team: Team) -> None:
    own = _make(client, team.mr_a, "DOCTOR")
    plan_id = _plan(client, team.mr_a, "DOCTOR", own).json()["id"]
    fu_id = _follow_up(client, team.mr_a, "DOCTOR", own).json()["id"]
    client.put(f"/api/v1/customers/doctors/{own}", headers=team.admin, json={"is_active": False})
    assert plan_id in {p["id"] for p in client.get("/api/v1/dcr/plans", headers=team.mr_a).json()}
    assert fu_id in {f["id"] for f in client.get("/api/v1/dcr/follow-ups", headers=team.mr_a).json()}
    assert plan_id not in {p["id"] for p in client.get("/api/v1/dcr/plans", headers=team.mr_b).json()}


# ---------------------------------------------------------------- reports
def _load_reports() -> None:
    from seed import seed_report_definitions

    with TestingSessionLocal() as db:
        seed_report_definitions.run(db)
        db.commit()


def test_customer_reports_never_show_another_mrs_customers(client: TestClient, team: Team) -> None:
    _load_reports()
    tid = _territory(client, team.admin)
    _give(client, team.admin, tid, team.id_a)
    _give(client, team.admin, tid, team.id_b)
    mine = _make(client, team.mr_a, "DOCTOR")
    theirs = _make(client, team.mr_b, "DOCTOR")
    in_territory = _make(client, team.admin, "DOCTOR", territory_id=tid)
    code = lambda cid: client.get(f"/api/v1/customers/doctors/{cid}", headers=team.admin).json()["code"]  # noqa: E731
    mine_code, theirs_code, terr_code = code(mine), code(theirs), code(in_territory)
    res = client.post("/api/v1/reports/doctor_list/run", headers=team.mr_a, json={"filters": {}, "page_size": 100})
    assert res.status_code == 200, res.text
    text = str(res.json()["rows"])
    assert mine_code in text and theirs_code not in text and terr_code not in text


def test_unassigned_customers_report_is_scoped(client: TestClient, team: Team) -> None:
    _load_reports()
    url = "/api/v1/reports/unassigned_customers_division/run"
    mine = client.post("/api/v1/customers/doctors", headers=team.mr_a, json={"full_name": "Zz Mine Report Doc", **SPOT}).json()
    other = client.post("/api/v1/customers/doctors", headers=team.mr_c, json={"full_name": "Zz Other Report Doc", **SPOT}).json()
    assert client.post(url, headers=team.mr_a, json={"filters": {}, "page_size": 100}).status_code == 403
    manager_view = str(client.post(url, headers=team.mgr_a, json={"filters": {}, "page_size": 500}).json()["rows"])
    assert mine["full_name"] in manager_view and other["full_name"] not in manager_view
    admin_view = str(client.post(url, headers=team.admin, json={"filters": {}, "page_size": 500}).json()["rows"])
    assert mine["full_name"] in admin_view and other["full_name"] in admin_view


# ---------------------------------------------------------------- other modules that list customers
@pytest.mark.parametrize(("module", "ctype"), [("new-doctors", "DOCTOR"), ("new-chemists", "CHEMIST"), ("new-stockists", "STOCKIST")])
def test_workflow_new_customer_lists_and_counts_are_creator_scoped(
    client: TestClient, team: Team, module: str, ctype: str
) -> None:
    own = _make(client, team.mr_a, ctype)
    foreign = _make(client, team.mr_b, ctype)
    by_admin = _make(client, team.admin, ctype)

    def listed(headers: dict[str, str]) -> set[int]:
        res = client.get(f"/api/v1/workflow/{module}", headers=headers, params={"box": "applied", "limit": 200})
        assert res.status_code == 200, res.text
        return {item["entity_id"] for item in res.json()}

    assert listed(team.mr_a) == {own}  # not a colleague's, not Admin's, not the company's
    assert {own, foreign} <= listed(team.mgr_a) and by_admin not in listed(team.mgr_a)
    assert {own, foreign, by_admin} <= listed(team.admin)
    counts = client.get(f"/api/v1/workflow/{module}/summary", headers=team.mr_a)
    assert counts.status_code == 200 and counts.json()["applied"] == 1


def test_missing_doctor_metric_never_falls_back_to_the_whole_company(client: TestClient, team: Team) -> None:
    mine = client.post("/api/v1/customers/doctors", headers=team.mr_a, json={"full_name": "Zz Missing Mine", **SPOT}).json()
    theirs = client.post("/api/v1/customers/doctors", headers=team.mr_b, json={"full_name": "Zz Missing Theirs", **SPOT}).json()
    client.post("/api/v1/customers/doctors", headers=team.admin, json={"full_name": "Zz Missing Admin", **SPOT})
    url = f"/api/v1/dashboard/visits-summary/{team.id_a}/metrics/missing_doctor"
    res = client.get(url, headers=team.mr_a, params={"from": TODAY, "to": TODAY})
    assert res.status_code == 200, res.text
    text = str(res.json())
    assert mine["full_name"] in text
    assert theirs["full_name"] not in text and "Zz Missing Admin" not in text
    # an MR with no customers of their own sees nothing, instead of every doctor in the company
    res_c = client.get(f"/api/v1/dashboard/visits-summary/{team.id_c}/metrics/missing_doctor", headers=team.mr_c,
                       params={"from": TODAY, "to": TODAY})
    assert res_c.status_code == 200 and "Zz Missing" not in str(res_c.json())
