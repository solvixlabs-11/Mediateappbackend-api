"""customer_assignments: the permanent MR/Manager customer assignment (Stage 2).

Rules under test
* One central table, real FKs, ONE active assignment per customer (enforced by the database), full history.
* Admin assigns/reassigns/closes; MR/Manager may not.
* D1 a customer created by an MR/Manager is assigned to the creator automatically (Admin-created: not assigned).
* D3 an employee with active assignments cannot be deactivated.
* D4 after reassignment the previous MR cannot start new work on the customer; history stays readable.
* Visibility switches to the assignment table only when ``CUSTOMER_ACCESS_MODE=assignment``; the default
  (``creator``) keeps today's behaviour, so nobody's list becomes empty before Admin has assigned customers.
* Assigned to an MR -> that MR + their *current* Manager. Assigned to a Manager -> only that Manager (+ Admin).
"""

# ruff: noqa: F811  (the `team` fixture is imported from test_customer_isolation and then used as an argument)
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.modules.customers import scope as scope_module
from app.modules.customers.models import CustomerAssignment, Doctor
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import (  # noqa: F401  (fixtures are collected from here)
    TYPES,
    Team,
    _follow_up,
    _listed,
    _make,
    _open,
    _remove_territory_masters_created_here,
    _visit,
    team,
)
from tests.test_rbac_policy import _assign
from tests.test_security_phase1 import _create_user

API = "/api/v1/customers/assignments"


def _assign_customer(client: TestClient, admin: dict[str, str], ctype: str, cid: int, employee_id: int):
    return client.post(API, headers=admin, json={"customer_type": ctype, "customer_id": cid, "employee_id": employee_id})


def _active(client: TestClient, admin: dict[str, str], **params):
    res = client.get(API, headers=admin, params={"status": "active", "limit": 500, **params})
    assert res.status_code == 200, res.text
    return res.json()


@pytest.fixture
def assignment_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope_module, "access_mode", lambda: "assignment")


# ------------------------------------------------------------------ admin-only management
def test_only_admin_can_manage_assignments(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    for headers in (team.mr_a, team.mgr_a):
        assert _assign_customer(client, headers, "DOCTOR", cid, team.id_a).status_code == 403
        assert client.get(API, headers=headers).status_code == 403
        assert client.get(f"{API}/unassigned", headers=headers).status_code == 403
        assert client.get(f"{API}/summary", headers=headers).status_code == 403
    assert _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).status_code == 201


@pytest.mark.parametrize("ctype", list(TYPES))
def test_admin_assigns_each_customer_type_and_records_who_and_when(client: TestClient, team: Team, ctype: str) -> None:
    cid = _make(client, team.admin, ctype)
    res = _assign_customer(client, team.admin, ctype, cid, team.id_a)
    assert res.status_code == 201, res.text
    row = res.json()
    assert row["customer_type"] == ctype and row["customer_id"] == cid
    assert row["employee_id"] == team.id_a and row["is_active"] is True
    assert row["assignment_source"] == "ADMIN" and row["assigned_at"] and row["assigned_by_id"]
    assert row["unassigned_at"] is None


def test_assign_validations(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    admin_id = client.get("/api/v1/auth/me", headers=team.admin).json()["id"]
    assert _assign_customer(client, team.admin, "DOCTOR", cid, admin_id).status_code == 422  # not an MR/Manager
    assert _assign_customer(client, team.admin, "DOCTOR", 99999999, team.id_a).status_code == 404
    assert _assign_customer(client, team.admin, "DOCTOR", cid, 99999999).status_code == 404
    assert _assign_customer(client, team.admin, "NURSE", cid, team.id_a).status_code == 422
    id_x, _, _ = _create_user(client, team.admin, "MR")
    assert client.patch(f"/api/v1/users/{id_x}/status", headers=team.admin, json={"is_active": False}).status_code == 200
    assert _assign_customer(client, team.admin, "DOCTOR", cid, id_x).status_code == 422  # inactive employee


def test_deleted_customer_cannot_be_assigned(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    assert client.delete(f"/api/v1/customers/doctors/{cid}", headers=team.admin).status_code in (200, 204)
    assert _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).status_code == 404


def test_customer_deleted_outside_the_api_drops_out_of_active_list_and_summary(client: TestClient, team: Team) -> None:
    """A master re-import soft-deletes assigned customers directly in the DB (assignment left open).

    The MR no longer sees them, so the Admin's current-assignment list and counts must not show them either;
    their assignment history stays readable.
    """
    kept, gone = _make(client, team.admin, "DOCTOR"), _make(client, team.admin, "DOCTOR")
    chem = _make(client, team.admin, "CHEMIST")
    for ctype, cid in (("DOCTOR", kept), ("DOCTOR", gone), ("CHEMIST", chem)):
        assert _assign_customer(client, team.admin, ctype, cid, team.id_a).status_code == 201
    with TestingSessionLocal() as db:
        doc = db.get(Doctor, gone)
        doc.is_deleted, doc.is_active = True, False
        db.commit()

    mine = {(a["customer_type"], a["customer_id"]) for a in _active(client, team.admin, employee_id=team.id_a)}
    assert ("DOCTOR", kept) in mine and ("CHEMIST", chem) in mine
    assert ("DOCTOR", gone) not in mine
    a = {r["employee_id"]: r for r in client.get(f"{API}/summary", headers=team.admin).json()["employees"]}[team.id_a]
    assert (a["total_doctors"], a["total_chemists"]) == (1, 1)
    hist = client.get(f"{API}/history", headers=team.admin, params={"customer_type": "DOCTOR", "customer_id": gone})
    assert hist.status_code == 200 and len(hist.json()) == 1
    everything = client.get(API, headers=team.admin, params={"status": "all", "employee_id": team.id_a, "limit": 500})
    assert ("DOCTOR", gone) in {(r["customer_type"], r["customer_id"]) for r in everything.json()}


def test_same_employee_twice_is_a_conflict_and_reassign_keeps_history(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    first = _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).json()
    assert _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).status_code == 409
    second = _assign_customer(client, team.admin, "DOCTOR", cid, team.id_b)
    assert second.status_code == 201, second.text
    active = [a for a in _active(client, team.admin, customer_type="DOCTOR") if a["customer_id"] == cid]
    assert [a["employee_id"] for a in active] == [team.id_b]
    hist = client.get(f"{API}/history", headers=team.admin, params={"customer_type": "DOCTOR", "customer_id": cid}).json()
    assert len(hist) == 2
    closed = next(h for h in hist if h["id"] == first["id"])
    assert closed["is_active"] is False and closed["unassigned_at"] and closed["unassigned_by_id"]


def test_assignment_never_changes_original_creator(client: TestClient, team: Team) -> None:
    cid = _make(client, team.mr_a, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_c)
    with TestingSessionLocal() as db:
        assert db.get(Doctor, cid).created_by == team.id_a


def test_close_assignment(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "CHEMIST")
    aid = _assign_customer(client, team.admin, "CHEMIST", cid, team.id_a).json()["id"]
    assert client.post(f"{API}/{aid}/close", headers=team.mr_a).status_code == 403
    res = client.post(f"{API}/{aid}/close", headers=team.admin, json={"notes": "left"})
    assert res.status_code == 200 and res.json()["is_active"] is False
    assert client.post(f"{API}/{aid}/close", headers=team.admin).status_code == 409  # already closed
    assert client.post(f"{API}/99999999/close", headers=team.admin).status_code == 404
    assert not [a for a in _active(client, team.admin, customer_type="CHEMIST") if a["customer_id"] == cid]


# ------------------------------------------------------------------ database-level guarantees
def test_database_rejects_a_second_active_assignment_and_bad_shapes(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    chem = _make(client, team.admin, "CHEMIST")
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a)
    admin_id = client.get("/api/v1/auth/me", headers=team.admin).json()["id"]

    def row(**kw):
        base = {"customer_type": "DOCTOR", "employee_id": team.id_b, "assigned_by": admin_id, "is_active": True}
        return CustomerAssignment(**{**base, **kw})

    from app.db.mixins import utc_now

    now = utc_now()
    bad = {
        "second active": row(doctor_id=cid, assigned_at=now),
        "two customer fks": row(doctor_id=cid, chemist_id=chem, is_active=False, unassigned_at=now, assigned_at=now),
        "type/fk mismatch": row(customer_type="DOCTOR", chemist_id=chem, assigned_at=now),
        "active with unassigned_at": row(doctor_id=cid, is_active=True, unassigned_at=now, assigned_at=now),
        "closed without unassigned_at": row(doctor_id=cid, is_active=False, assigned_at=now),
    }
    for label, obj in bad.items():
        with TestingSessionLocal() as db:
            db.add(obj)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()
            assert label  # each shape must be rejected by the database itself


# ------------------------------------------------------------------ D1 auto-assign on create
@pytest.mark.parametrize("ctype", list(TYPES))
def test_customer_created_by_mr_or_manager_is_assigned_to_the_creator(client: TestClient, team: Team, ctype: str) -> None:
    by_mr = _make(client, team.mr_a, ctype)
    by_mgr = _make(client, team.mgr_a, ctype)
    by_admin = _make(client, team.admin, ctype)
    rows = {a["customer_id"]: a for a in _active(client, team.admin, customer_type=ctype)}
    assert rows[by_mr]["employee_id"] == team.id_a and rows[by_mr]["assignment_source"] == "ON_CREATE"
    assert rows[by_mgr]["employee_id"] == team.id_mgr_a and rows[by_mgr]["assignment_source"] == "ON_CREATE"
    assert by_admin not in rows  # Admin-created customers are never assigned automatically
    review = client.get(f"{API}/unassigned", headers=team.admin, params={"limit": 500}).json()
    assert by_admin in {r["customer_id"] for r in review if r["customer_type"] == ctype}
    assert by_mr not in {r["customer_id"] for r in review if r["customer_type"] == ctype}


# ------------------------------------------------------------------ creator-only mode (legacy switch)
def test_creator_mode_ignores_assignments(client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope_module, "access_mode", lambda: "creator")
    cid = _make(client, team.mr_a, "DOCTOR")
    assert cid in _listed(client, team.mr_a, "DOCTOR")
    admin_made = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", admin_made, team.id_a)
    assert admin_made not in _listed(client, team.mr_a, "DOCTOR")  # creator rule only, when asked for


def test_default_mode_is_both(client: TestClient, team: Team) -> None:
    assert scope_module.access_mode() == "both"


# ------------------------------------------------------------------ assignment-mode visibility
@pytest.mark.usefixtures("assignment_mode")
@pytest.mark.parametrize("ctype", list(TYPES))
def test_assigned_to_mr_visible_to_that_mr_and_current_manager_only(client: TestClient, team: Team, ctype: str) -> None:
    cid = _make(client, team.admin, ctype)
    for h in (team.mr_a, team.mr_b, team.mgr_a):
        assert _open(client, h, ctype, cid).status_code == 403  # unassigned: Admin only
    _assign_customer(client, team.admin, ctype, cid, team.id_a)
    assert _open(client, team.mr_a, ctype, cid).status_code == 200
    assert _open(client, team.mgr_a, ctype, cid).status_code == 200
    assert cid in _listed(client, team.mr_a, ctype) and cid in _listed(client, team.mgr_a, ctype)
    for h in (team.mr_b, team.mr_c, team.mgr_b):  # same-team MR, other team, other manager
        assert _open(client, h, ctype, cid).status_code == 403
        assert cid not in _listed(client, h, ctype)
    assert _open(client, team.admin, ctype, cid).status_code == 200


@pytest.mark.usefixtures("assignment_mode")
@pytest.mark.parametrize("ctype", list(TYPES))
def test_assigned_to_manager_is_visible_to_that_manager_only(client: TestClient, team: Team, ctype: str) -> None:
    cid = _make(client, team.admin, ctype)
    _assign_customer(client, team.admin, ctype, cid, team.id_mgr_a)
    assert _open(client, team.mgr_a, ctype, cid).status_code == 200
    for h in (team.mr_a, team.mr_b, team.mr_c, team.mgr_b):  # not even the Manager's own MRs
        assert _open(client, h, ctype, cid).status_code == 403
        assert cid not in _listed(client, h, ctype)
    assert _open(client, team.admin, ctype, cid).status_code == 200


@pytest.mark.usefixtures("assignment_mode")
def test_territory_and_creator_grant_nothing_in_assignment_mode(client: TestClient, team: Team) -> None:
    cid = _make(client, team.mr_a, "DOCTOR")  # auto-assigned to A
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_c)  # Admin moves it to C
    assert _open(client, team.mr_a, "DOCTOR", cid).status_code == 403  # creator no longer has access
    assert _open(client, team.mr_c, "DOCTOR", cid).status_code == 200


@pytest.mark.usefixtures("assignment_mode")
def test_manager_reassignment_moves_access_with_the_mr(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a)
    assert _open(client, team.mgr_a, "DOCTOR", cid).status_code == 200
    _assign(client, team.admin, team.id_a, team.id_mgr_b)  # MR A moves to Manager B
    assert _open(client, team.mgr_a, "DOCTOR", cid).status_code == 403
    assert _open(client, team.mgr_b, "DOCTOR", cid).status_code == 200


# ------------------------------------------------------------------ D4 after reassignment
@pytest.mark.usefixtures("assignment_mode")
def test_previous_mr_cannot_start_new_work_but_history_stays_readable(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a)
    visit = _visit(client, team.mr_a, "DOCTOR", cid)
    assert visit.status_code in (200, 201), visit.text
    visit_id = visit.json()["id"]
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_b)  # reassigned to MR B
    assert _visit(client, team.mr_a, "DOCTOR", cid).status_code == 403
    assert _follow_up(client, team.mr_a, "DOCTOR", cid).status_code == 403
    assert _visit(client, team.mr_b, "DOCTOR", cid).status_code in (200, 201)
    old = client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mr_a)  # the old record is untouched
    assert old.status_code == 200 and old.json()["id"] == visit_id


@pytest.mark.usefixtures("assignment_mode")
def test_unassigned_customer_cannot_be_used_for_new_work(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "CHEMIST")
    assert _visit(client, team.mr_a, "CHEMIST", cid).status_code == 403
    assert _visit(client, team.admin, "CHEMIST", cid).status_code in (200, 201)


# ------------------------------------------------------------------ D3 deactivation guard
def test_employee_with_active_assignments_cannot_be_deactivated(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    aid = _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).json()["id"]
    res = client.patch(f"/api/v1/users/{team.id_a}/status", headers=team.admin, json={"is_active": False})
    assert res.status_code == 409, res.text
    assert "assign" in res.text.lower()
    assert client.post(f"{API}/{aid}/close", headers=team.admin).status_code == 200
    # the MR's own auto-assigned customers (if any) would also block; this MR has none
    own = _active(client, team.admin, employee_id=team.id_a)
    assert own == []
    assert client.patch(f"/api/v1/users/{team.id_a}/status", headers=team.admin, json={"is_active": False}).status_code == 200


def test_reactivating_is_never_blocked(client: TestClient, team: Team) -> None:
    assert client.patch(f"/api/v1/users/{team.id_c}/status", headers=team.admin, json={"is_active": False}).status_code == 200
    assert client.patch(f"/api/v1/users/{team.id_c}/status", headers=team.admin, json={"is_active": True}).status_code == 200


# ------------------------------------------------------------------ reports and counts
def test_summary_counts_direct_and_via_mr_without_double_counting(client: TestClient, team: Team) -> None:
    d1, d2 = _make(client, team.admin, "DOCTOR"), _make(client, team.admin, "DOCTOR")
    c1, s1 = _make(client, team.admin, "CHEMIST"), _make(client, team.admin, "STOCKIST")
    for ctype, cid, emp in (("DOCTOR", d1, team.id_a), ("DOCTOR", d2, team.id_b), ("CHEMIST", c1, team.id_mgr_a),
                            ("STOCKIST", s1, team.id_a)):
        assert _assign_customer(client, team.admin, ctype, cid, emp).status_code == 201
    summary = client.get(f"{API}/summary", headers=team.admin).json()
    by_id = {r["employee_id"]: r for r in summary["employees"]}
    a = by_id[team.id_a]
    assert (a["total_doctors"], a["total_chemists"], a["total_stockists"], a["total_customers"]) == (1, 0, 1, 2)
    m = {r["manager_id"]: r for r in summary["managers"]}[team.id_mgr_a]
    assert (m["direct_total"], m["via_mr_total"], m["grand_total_distinct"]) == (1, 3, 4)
    assert (m["direct_chemists"], m["via_mr_doctors"], m["via_mr_stockists"]) == (1, 2, 1)
    other = {r["manager_id"]: r for r in summary["managers"]}[team.id_mgr_b]
    assert other["grand_total_distinct"] == 0


@pytest.mark.usefixtures("assignment_mode")
def test_doctor_report_follows_assignment(client: TestClient, team: Team) -> None:
    from seed import seed_report_definitions

    with TestingSessionLocal() as db:
        seed_report_definitions.run(db)
        db.commit()
    mine, theirs = _make(client, team.admin, "DOCTOR"), _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", mine, team.id_a)
    _assign_customer(client, team.admin, "DOCTOR", theirs, team.id_b)
    with TestingSessionLocal() as db:
        code_mine, code_theirs = db.get(Doctor, mine).code, db.get(Doctor, theirs).code
    res = client.post("/api/v1/reports/doctor_list/run", headers=team.mr_a, json={"filters": {}, "page_size": 100})
    text = str(res.json()["rows"])
    assert code_mine in text and code_theirs not in text


def test_unassigned_review_shows_origin_and_history_counts(client: TestClient, team: Team) -> None:
    cid = _make(client, team.admin, "DOCTOR")
    row = next(r for r in client.get(f"{API}/unassigned", headers=team.admin, params={"limit": 500}).json()
               if r["customer_id"] == cid)
    assert row["origin"] == "CREATED BY ADMIN" and row["visit_count"] == 0
    _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a)
    assert cid not in {r["customer_id"] for r in client.get(f"{API}/unassigned", headers=team.admin,
                                                            params={"limit": 500}).json() if r["customer_type"] == "DOCTOR"}


# ------------------------------------------------------------------ whole life cycle (what Web and Mobile do)
@pytest.mark.usefixtures("assignment_mode")
def test_full_assignment_lifecycle_across_the_team(client: TestClient, team: Team) -> None:
    spot = {"latitude": 21.1702, "longitude": 72.8311, "radius_meters": 5000}
    cid = _make(client, team.admin, "DOCTOR")

    # 1. unassigned: only Admin works with it; nobody in the field sees it (list, id, nearby, new work)
    assert cid in {r["customer_id"] for r in client.get(f"{API}/unassigned", headers=team.admin, params={"limit": 500}).json()
                   if r["customer_type"] == "DOCTOR"}
    for h in (team.mr_a, team.mgr_a):
        assert cid not in _listed(client, h, "DOCTOR")
        assert _visit(client, h, "DOCTOR", cid).status_code == 403

    # 2. Admin assigns it to MR A: MR A and Manager A work with it; MR B, MR C and Manager B do not
    assert _assign_customer(client, team.admin, "DOCTOR", cid, team.id_a).status_code == 201

    def near(h: dict[str, str]) -> set[int]:
        res = client.get("/api/v1/customers/nearby", headers=h, params=spot).json()
        return {i["id"] for i in res if i["customer_type"] == "DOCTOR"}

    assert cid in near(team.mr_a) and cid in near(team.mgr_a) and cid not in near(team.mr_b) and cid not in near(team.mgr_b)
    visit_id = _visit(client, team.mr_a, "DOCTOR", cid).json()["id"]
    assert _open(client, team.mgr_a, "DOCTOR", cid).status_code == 200
    for h in (team.mr_b, team.mr_c, team.mgr_b):
        assert _open(client, h, "DOCTOR", cid).status_code == 403

    # 3. Admin reassigns to Manager B directly: MR A loses it, Manager B (only) gains it, history keeps both rows
    assert _assign_customer(client, team.admin, "DOCTOR", cid, team.id_mgr_b).status_code == 201
    assert _open(client, team.mr_a, "DOCTOR", cid).status_code == 403
    assert _open(client, team.mgr_a, "DOCTOR", cid).status_code == 403
    assert _open(client, team.mr_c, "DOCTOR", cid).status_code == 403  # Manager B's own MR: direct Manager assignment
    assert _open(client, team.mgr_b, "DOCTOR", cid).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{visit_id}", headers=team.mr_a).status_code == 200  # history intact
    hist = client.get(f"{API}/history", headers=team.admin, params={"customer_type": "DOCTOR", "customer_id": cid}).json()
    assert [h["employee_id"] for h in hist][:2] == [team.id_mgr_b, team.id_a] and sum(h["is_active"] for h in hist) == 1

    # 4. Admin closes it: back to the worklist, Admin only
    active_id = next(h["id"] for h in hist if h["is_active"])
    assert client.post(f"{API}/{active_id}/close", headers=team.admin).status_code == 200
    assert _open(client, team.mgr_b, "DOCTOR", cid).status_code == 403
    assert _open(client, team.admin, "DOCTOR", cid).status_code == 200
