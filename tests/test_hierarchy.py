"""Territory Hierarchy: mapping rules, history, status, field-work blocking and team scoping."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.security import hash_password
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import Designation, TerritoryMaster
from app.modules.settings.models import AppSetting
from app.modules.settings.service import SettingsService
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User
from tests.auth_helpers import sign_in
from tests.conftest import TestingSessionLocal as SessionLocal

URL = "/api/v1/hierarchy"
ADMIN = "admin@mediatehealthcare.com"
MANAGER = "manager@mediatehealthcare.com"
MR1 = "mr@mediatehealthcare.com"
MR2 = "mr2@mediatehealthcare.com"
EXTRA_MANAGER = "manager2.hierarchy@example.test"
KEY = "territory.assignment_enforcement"


def _uid(email: str) -> int:
    with SessionLocal() as db:
        return db.query(User).filter(User.email == email).one().id


def _terr(code: str) -> int:
    with SessionLocal() as db:
        return db.query(TerritoryMaster).filter(TerritoryMaster.code == code).one().id


def _h(client: TestClient, email: str) -> dict[str, str]:
    response = sign_in(client, email, "x")
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _set_enforcement(on: bool) -> None:
    with SessionLocal() as db:
        db.query(AppSetting).filter(AppSetting.key == KEY).delete()
        if on:
            db.add(AppSetting(key=KEY, group="TERRITORY", value="ON", value_type="STRING"))
        db.commit()
        SettingsService(db).invalidate_cache()


@pytest.fixture(autouse=True)
def isolate():
    """Each test starts with no mappings, the original manager links and enforcement OFF."""
    with SessionLocal() as db:
        snap = {k.id: (k.is_active, k.unassigned_at) for k in db.query(ManagerMRAssignment).all()}
    _set_enforcement(False)
    yield
    with SessionLocal() as db:
        db.query(EmployeeTerritoryMapping).delete()
        for link in db.query(ManagerMRAssignment).all():
            if link.id in snap:
                link.is_active, link.unassigned_at = snap[link.id]
            else:
                db.delete(link)
        extra = db.query(User).filter(User.email == EXTRA_MANAGER).first()
        if extra:
            db.query(EmployeeProfile).filter_by(user_id=extra.id).delete()
            db.delete(extra)
        db.commit()
    _set_enforcement(False)


def _extra_manager() -> int:
    with SessionLocal() as db:
        role = db.query(Role).filter(Role.code == "MANAGER").one()
        user = User(
            email=EXTRA_MANAGER,
            full_name="Other Manager",
            hashed_password=hash_password("unused-test-password"),
            role_id=role.id,
            is_active=True,
            registration_code="HIER-MGR2",
            phone="+919876543299",
        )
        db.add(user)
        db.flush()
        db.add(EmployeeProfile(user_id=user.id))
        db.commit()
        return user.id


def _map(client, h, employee, territory, **extra):
    body = {"employee_id": employee, "territory_id": territory, **extra}
    return client.post(f"{URL}/mappings", json=body, headers=h)


def _setup_team(client, admin):
    """Manager on territory '1', MR1 on '10' under it. Returns (manager_id, mr_id)."""
    m, r = _uid(MANAGER), _uid(MR1)
    assert _map(client, admin, m, _terr("1")).status_code == 201
    res = _map(client, admin, r, _terr("10"), manager_id=m)
    assert res.status_code == 201, res.text
    return m, r


# ------------------------------------------------------------------ A. pending MR
def test_new_mr_is_pending_but_can_sign_in(client: TestClient) -> None:
    mr = _h(client, MR1)  # sign-in itself is not blocked
    me = client.get(f"{URL}/me", headers=mr).json()
    assert me["status"] == "PENDING" and "NO_TERRITORY" in me["reasons"]
    assert me["message"] == "Your territory has not been assigned yet. Please contact your Admin or Manager."


def test_admin_is_never_pending(client: TestClient) -> None:
    assert client.get(f"{URL}/me", headers=_h(client, ADMIN)).json()["status"] == "NOT_REQUIRED"


def test_pending_mr_blocked_from_field_work_when_enforced(client: TestClient) -> None:
    _set_enforcement(True)
    mr = _h(client, MR1)
    res = client.post(
        "/api/v1/attendance/check-in",
        json={"latitude": 19.07, "longitude": 72.87, "accuracy_m": 10},
        headers=mr,
    )
    assert res.status_code == 403 and res.json()["code"] == "TERRITORY_ASSIGNMENT_REQUIRED", res.text
    # reading and the status call stay open
    assert client.get(f"{URL}/me", headers=mr).status_code == 200


def test_not_blocked_when_enforcement_off(client: TestClient) -> None:
    res = client.post("/api/v1/attendance/check-in", json={}, headers=_h(client, MR1))
    assert res.json().get("code") != "TERRITORY_ASSIGNMENT_REQUIRED"


def test_admin_unblocked_when_enforced(client: TestClient) -> None:
    _set_enforcement(True)
    res = client.post("/api/v1/attendance/check-in", json={}, headers=_h(client, ADMIN))
    assert res.json().get("code") != "TERRITORY_ASSIGNMENT_REQUIRED"


# ------------------------------------------------------------------ B. assignment
def test_assignment_activates_mr_and_unblocks_field_work(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _setup_team(client, admin)
    mr = _h(client, MR1)
    me = client.get(f"{URL}/me", headers=mr).json()
    assert me["status"] == "ACTIVE" and me["manager"]["id"] == m and me["territory"]["code"] == "10"
    _set_enforcement(True)
    res = client.post("/api/v1/attendance/check-in", json={}, headers=mr)
    assert res.json().get("code") != "TERRITORY_ASSIGNMENT_REQUIRED"


def test_all_mapping_fields_are_stored(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m = _uid(MANAGER)
    with SessionLocal() as db:
        des = db.query(Designation).filter(Designation.code == "MR").one().id
    body = {
        "manager_id": None,
        "parent_territory_id": None,
        "ref_territory_id": _terr("2"),
        "designation_id": des,
        "ref_code": "REF-1",
        "location_enabled": True,
        "is_live_trackable": True,
        "geofence_enabled": True,
        "effective_from": "2020-01-01T00:00:00Z",
    }
    res = _map(client, admin, m, _terr("1"), **body)
    assert res.status_code == 201, res.text
    got = res.json()
    assert got["ref_territory"]["code"] == "2" and got["designation"] == "MR"
    assert got["ref_code"] == "REF-1" and got["location_enabled"] is True
    assert got["is_live_trackable"] is True and got["geofence_enabled"] is True
    assert got["effective_from"].startswith("2020-01-01") and got["status"] == "ACTIVE"


def test_future_effective_date_stays_pending(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m = _uid(MANAGER)
    assert _map(client, admin, m, _terr("1"), effective_from="2999-01-01T00:00:00Z").status_code == 201
    me = client.get(f"{URL}/me", headers=_h(client, MANAGER)).json()
    assert me["status"] == "PENDING" and "NOT_EFFECTIVE_YET" in me["reasons"]


# ------------------------------------------------------------------ validation
def test_validation_rules(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _uid(MANAGER), _uid(MR1)
    # an MR needs a manager; the manager needs a territory first
    assert _map(client, admin, r, _terr("10")).status_code == 422
    res = _map(client, admin, r, _terr("10"), manager_id=m)
    assert res.status_code == 422 and "no active territory" in res.json()["detail"]
    assert _map(client, admin, m, _terr("1")).status_code == 201
    # managers cannot sit under managers; the target must be a Manager
    assert _map(client, admin, _uid(MR2), _terr("11"), manager_id=_uid(MR1)).status_code == 422
    assert _map(client, admin, _uid(MR2), _terr("11"), manager_id=999999).status_code == 422
    # duplicate active mapping
    dup = _map(client, admin, m, _terr("2"))
    assert dup.status_code == 409 and dup.json()["code"] == "DUPLICATE_ACTIVE_MAPPING"
    # admin accounts cannot be mapped; unknown employee / territory
    assert _map(client, admin, _uid(ADMIN), _terr("2")).status_code == 422
    assert _map(client, admin, 999999, _terr("2")).status_code == 404
    assert _map(client, admin, r, 999999, manager_id=m).status_code == 422
    # inactive territory
    with SessionLocal() as db:
        db.get(TerritoryMaster, _terr("12")).is_active = False
        db.commit()
    try:
        assert _map(client, admin, r, _terr("12"), manager_id=m).status_code == 422
    finally:
        with SessionLocal() as db:
            db.get(TerritoryMaster, _terr("12")).is_active = True
            db.commit()
    # inactive manager
    with SessionLocal() as db:
        db.get(User, m).is_active = False
        db.commit()
    try:
        assert _map(client, admin, r, _terr("10"), manager_id=m).status_code == 422
    finally:
        with SessionLocal() as db:
            db.get(User, m).is_active = True
            db.commit()


def test_circular_and_scope_rules(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r1, r2 = _uid(MANAGER), _uid(MR1), _uid(MR2)
    assert _map(client, admin, m, _terr("1")).status_code == 201
    own = _map(client, admin, r1, _terr("10"), manager_id=m, parent_territory_id=_terr("10"))
    assert own.status_code == 422 and own.json()["code"] == "CIRCULAR_HIERARCHY"
    # 10 sits under the manager's 1 (default parent); 2 under 10 is fine
    assert _map(client, admin, r1, _terr("10"), manager_id=m).status_code == 201
    ok = _map(client, admin, r2, _terr("11"), manager_id=m, parent_territory_id=_terr("10"))
    assert ok.status_code == 201, ok.text
    # now make 1 a child of 11 -> would close a loop (1 -> 11 -> 10 -> 1)
    other = _extra_manager()
    loop = _map(client, admin, other, _terr("1"), parent_territory_id=_terr("11"))
    assert loop.status_code == 422 and loop.json()["code"] == "CIRCULAR_HIERARCHY", loop.text
    # a territory that already has a different parent cannot be re-parented by another employee
    clash = _map(client, admin, other, _terr("10"), parent_territory_id=_terr("11"))
    assert clash.status_code == 409 and clash.json()["code"] == "PARENT_CONFLICT"
    # an MR under the second manager must stay inside that manager's territory subtree
    assert _map(client, admin, other, _terr("3")).status_code == 201
    outside = _map(client, admin, _uid("mr2@mediatehealthcare.com"), _terr("20"), manager_id=other,
                   parent_territory_id=_terr("11"))
    assert outside.status_code in (409, 422)


# ------------------------------------------------------------------ history
def test_change_deactivate_reactivate_keep_history(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _setup_team(client, admin)
    first = client.get(f"{URL}/mappings?employee_id={r}", headers=admin).json()["items"][0]
    body = {"employee_id": r, "territory_id": _terr("11"), "manager_id": m}
    changed = client.put(f"{URL}/mappings/{first['id']}", json=body, headers=admin)
    assert changed.status_code == 200, changed.text
    assert changed.json()["territory"]["code"] == "11" and changed.json()["id"] != first["id"]
    history = client.get(f"{URL}/mappings?employee_id={r}&status=all", headers=admin).json()
    assert history["total"] == 2
    assert sum(1 for i in history["items"] if i["is_active"]) == 1
    old = next(i for i in history["items"] if i["id"] == first["id"])
    assert old["status"] == "CLOSED" and old["unassigned_at"] is not None and old["territory"]["code"] == "10"

    active_id = changed.json()["id"]
    off = client.post(f"{URL}/mappings/{active_id}/deactivate", json={}, headers=admin)
    assert off.status_code == 200 and off.json()["status"] == "CLOSED"
    me = client.get(f"{URL}/me", headers=_h(client, MR1)).json()
    assert me["status"] == "PENDING" and "NO_MANAGER" in me["reasons"]
    assert client.post(f"{URL}/mappings/{active_id}/deactivate", json={}, headers=admin).status_code == 409

    on = client.post(f"{URL}/mappings/{active_id}/reactivate", json={}, headers=admin)
    assert on.status_code == 200 and on.json()["status"] == "ACTIVE"
    assert client.get(f"{URL}/mappings?employee_id={r}&status=all", headers=admin).json()["total"] == 3
    assert client.get(f"{URL}/me", headers=_h(client, MR1)).json()["status"] == "ACTIVE"
    with SessionLocal() as db:  # manager link follows the mapping
        links = db.query(ManagerMRAssignment).filter_by(mr_id=r, is_active=True).all()
        assert len(links) == 1 and links[0].manager_id == m


def test_changing_manager_moves_the_team_link(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _setup_team(client, admin)
    other = _extra_manager()
    assert _map(client, admin, other, _terr("3")).status_code == 201
    mapping = client.get(f"{URL}/mappings?employee_id={r}", headers=admin).json()["items"][0]
    res = client.put(
        f"{URL}/mappings/{mapping['id']}",
        json={"employee_id": r, "territory_id": _terr("3"), "manager_id": other},
        headers=admin,
    )
    assert res.status_code == 200, res.text
    with SessionLocal() as db:
        active = db.query(ManagerMRAssignment).filter_by(mr_id=r, is_active=True).all()
        assert [a.manager_id for a in active] == [other]
        assert db.query(ManagerMRAssignment).filter_by(mr_id=r, manager_id=m).count() >= 1  # history kept


# ------------------------------------------------------------------ tree / pending / search
def test_tree_pending_and_search(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _setup_team(client, admin)
    tree = client.get(f"{URL}/tree", headers=admin).json()
    managers = tree["root"]["children"]
    mine = next(n for n in managers if n["user_id"] == m)
    assert [c["user_id"] for c in mine["children"]] == [r]
    assert mine["territory"]["code"] == "1" and mine["children"][0]["territory"]["code"] == "10"
    assert mine["children"][0]["status"] == "ACTIVE" and tree["total"] == tree["active"] + tree["pending"]
    pend = client.get(f"{URL}/pending", headers=admin).json()
    assert _uid(MR2) in [p["user_id"] for p in pend] and r not in [p["user_id"] for p in pend]
    found = client.get(f"{URL}/tree?search=MED900", headers=admin).json()
    assert found["matched"] == 1
    assert [c["user_id"] for n in found["root"]["children"] for c in n["children"]] == [r]
    by_terr = client.get(f"{URL}/tree?search=ALL INDIA", headers=admin).json()
    assert by_terr["matched"] >= 1
    assert client.get(f"{URL}/tree?status=inactive", headers=admin).status_code == 200


# ------------------------------------------------------------------ manager / MR scoping & security
def test_manager_sees_only_own_team_and_cannot_modify(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    m, r = _setup_team(client, admin)
    other = _extra_manager()
    assert _map(client, admin, other, _terr("3")).status_code == 201
    mgr = _h(client, MANAGER)
    tree = client.get(f"{URL}/tree", headers=mgr).json()
    ids = {n["user_id"] for n in tree["root"]["children"]}
    assert ids == {m} and tree["root"]["children"][0]["children"][0]["user_id"] == r
    listing = client.get(f"{URL}/mappings?status=all", headers=mgr).json()
    assert {i["employee"]["id"] for i in listing["items"]} <= {m, r}
    foreign = client.get(f"{URL}/mappings?employee_id={other}", headers=mgr).json()
    assert foreign["total"] == 0
    other_map = client.get(f"{URL}/mappings?employee_id={other}", headers=admin).json()["items"][0]["id"]
    assert client.get(f"{URL}/mappings/{other_map}", headers=mgr).status_code == 403
    assert {p["user_id"] for p in client.get(f"{URL}/pending", headers=mgr).json()} <= {m, r}
    # no hierarchy writes for a manager (direct API calls, changed ids)
    assert _map(client, mgr, _uid(MR2), _terr("11"), manager_id=m).status_code == 403
    assert client.put(f"{URL}/mappings/{other_map}", json={"employee_id": other, "territory_id": _terr("3")}, headers=mgr).status_code == 403
    assert client.post(f"{URL}/mappings/{other_map}/deactivate", json={}, headers=mgr).status_code == 403
    assert client.post(f"{URL}/mappings/{other_map}/reactivate", json={}, headers=mgr).status_code == 403


def test_mr_cannot_use_the_hierarchy_admin_apis(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    _setup_team(client, admin)
    mr = _h(client, MR1)
    assert client.get(f"{URL}/tree", headers=mr).status_code == 403
    assert client.get(f"{URL}/mappings", headers=mr).status_code == 403
    assert client.get(f"{URL}/pending", headers=mr).status_code == 403
    assert _map(client, mr, _uid(MR1), _terr("10"), manager_id=_uid(MANAGER)).status_code == 403
    assert client.get(f"{URL}/me", headers=mr).status_code == 200  # own status is always readable
    assert client.get(f"{URL}/me").status_code in (401, 403)


def test_manager_without_territory_is_blocked_too(client: TestClient) -> None:
    _set_enforcement(True)
    res = client.post("/api/v1/attendance/check-in", json={}, headers=_h(client, MANAGER))
    assert res.status_code == 403 and res.json()["code"] == "TERRITORY_ASSIGNMENT_REQUIRED"
