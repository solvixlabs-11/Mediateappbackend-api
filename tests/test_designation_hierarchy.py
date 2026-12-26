"""Designations + multi-level reporting: validation rules, recursive tree, and the migration's hierarchy step."""

import csv
import itertools
from datetime import datetime

import pytest
from sqlalchemy.orm import Session

from app.core.errors import AppException
from app.modules.customers.models import Chemist, CustomerAssignment
from app.modules.hierarchy.models import EmployeeTerritoryMapping as Mapping
from app.modules.hierarchy.ranks import DESIGNATION_RANK, DESIGNATION_ROLE, SUPPORTED_DESIGNATIONS
from app.modules.hierarchy.schemas import MappingInput
from app.modules.hierarchy.service import HierarchyService
from app.modules.masters.models import Designation, TerritoryMaster
from app.modules.users.models import ManagerMRAssignment, Role, User
from scripts import import_employees as imp
from tests.test_employee_migration import HEADER, _book, _row

_n = itertools.count(1)


@pytest.fixture(autouse=True)
def no_commit(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    """The service commits; keep these rows out of the shared test DB (other suites count territories/users)."""
    monkeypatch.setattr(db_session, "commit", db_session.flush)


def _designation(db: Session, name: str) -> Designation:
    row = db.query(Designation).filter(Designation.name == name).first()
    if row is None:
        row = Designation(name=name, code=name[:10], is_active=True)
        db.add(row)
        db.flush()
    return row


def _territory(db: Session, name: str) -> TerritoryMaster:
    row = db.query(TerritoryMaster).filter(TerritoryMaster.name == name).first()
    if row is None:
        row = TerritoryMaster(name=name, code=f"T{next(_n)}{name[:6]}".replace(" ", ""), is_active=True)
        db.add(row)
        db.flush()
    return row


def _user(db: Session, role: str, label: str) -> User:
    n = next(_n)
    r = db.query(Role).filter(Role.code == role).one()
    u = User(email=f"dh{n}.{label}@test.local", full_name=f"DH {label}", phone=f"91{n:08d}", role_id=r.id, hashed_password="x", is_active=True)
    db.add(u)
    db.flush()
    return u


def _admin(db: Session) -> User:
    return db.query(User).join(Role).filter(Role.code == "ADMIN").first()


def _map(svc, actor, emp, des, terr, boss=None):
    return svc.create(MappingInput(employee_id=emp.id, territory_id=terr.id, designation_id=des.id, manager_id=boss.id if boss else None), actor)


def test_designations_follow_the_client_ladder_and_map_to_a_role():
    assert set(SUPPORTED_DESIGNATIONS) == {"ADMIN", "MD", "DIRECTOR", "ZBH", "ZBM", "RBH", "DBH", "ARBH", "BH", "MR"}
    # client chart (2026-12-24): ZBH > RBH > ARBH > BH
    assert DESIGNATION_RANK["ZBH"] < DESIGNATION_RANK["RBH"] < DESIGNATION_RANK["ARBH"] < DESIGNATION_RANK["BH"]
    assert DESIGNATION_RANK["ZBM"] == DESIGNATION_RANK["ZBH"]  # older name for the same level
    assert DESIGNATION_ROLE["ADMIN"] == "ADMIN"
    assert DESIGNATION_ROLE["BH"] == DESIGNATION_ROLE["MR"] == "MR"  # BH is the field level
    assert all(DESIGNATION_ROLE[d] == "MANAGER" for d in ("MD", "DIRECTOR", "ZBH", "ZBM", "RBH", "DBH", "ARBH"))


def test_manager_reports_to_a_more_senior_manager_and_tree_is_multi_level(db_session: Session):
    svc, admin = HierarchyService(db_session), _admin(db_session)
    t = _territory(db_session, "DH ALL")
    zbh, rbh, arbh, bh = (_user(db_session, "MANAGER", "zbh"), _user(db_session, "MANAGER", "rbh"),
                          _user(db_session, "MANAGER", "arbh"), _user(db_session, "MR", "bh"))
    _map(svc, admin, zbh, _designation(db_session, "ZBH"), t)
    _map(svc, admin, rbh, _designation(db_session, "RBH"), t, zbh)
    a = _map(svc, admin, arbh, _designation(db_session, "ARBH"), t, rbh)
    _map(svc, admin, bh, _designation(db_session, "BH"), t, arbh)
    assert a.manager and a.manager.id == rbh.id
    # the link table (read by team scoping) now holds manager -> manager edges too
    links = {(x.manager_id, x.mr_id) for x in db_session.query(ManagerMRAssignment).filter(ManagerMRAssignment.unassigned_at.is_(None))}
    assert {(zbh.id, rbh.id), (rbh.id, arbh.id), (arbh.id, bh.id)} <= links
    tree = svc.tree(admin)
    node = next(c for c in tree.root.children if c.user_id == zbh.id)
    assert [c.user_id for c in node.children] == [rbh.id]
    assert node.children[0].children[0].user_id == arbh.id and node.children[0].children[0].children[0].user_id == bh.id
    assert node.designation == "ZBH"
    # an ARBH may also report straight to a ZBH (Chhattisgarh / Jharkhand in the client chart)
    skip = _user(db_session, "MANAGER", "arbh2")
    assert _map(svc, admin, skip, _designation(db_session, "ARBH"), t, zbh).manager.id == zbh.id


def test_manager_cannot_report_to_same_or_lower_rank_or_create_a_cycle(db_session: Session):
    svc, admin = HierarchyService(db_session), _admin(db_session)
    t = _territory(db_session, "DH ALL")
    a, b, c = (_user(db_session, "MANAGER", x) for x in "abc")
    _map(svc, admin, a, _designation(db_session, "RBH"), t)
    with pytest.raises(AppException) as same:
        _map(svc, admin, b, _designation(db_session, "RBH"), t, a)
    assert same.value.code == "DESIGNATION_ORDER"
    mb = _map(svc, admin, b, _designation(db_session, "ARBH"), t, a)
    with pytest.raises(AppException) as lower:  # a (RBH) under b (ARBH): wrong direction
        svc.change(svc.list_mappings(admin, employee_id=a.id).items[0].id, MappingInput(employee_id=a.id, territory_id=t.id, designation_id=_designation(db_session, "RBH").id, manager_id=b.id), admin)
    assert lower.value.code in ("DESIGNATION_ORDER", "CIRCULAR_HIERARCHY")
    with pytest.raises(AppException):  # cannot report to themselves
        _map(svc, admin, c, _designation(db_session, "ARBH"), t, c)
    assert mb.manager and mb.manager.id == a.id


def test_hierarchy_file_validation_catches_bad_rows():
    rows = {
        "MED01": {"designation": "ADMIN", "reports_to": ""},
        "A": {"designation": "MD", "reports_to": ""},
        "B": {"designation": "RBH", "reports_to": "A"},
        "C": {"designation": "RBH", "reports_to": "B"},      # same rank
        "D": {"designation": "MR", "reports_to": "NOPE"},    # unknown manager
        "E": {"designation": "CEO", "reports_to": "A"},      # unsupported designation
    }
    problems = " | ".join(imp.hierarchy_problems(rows, set(rows)))
    assert "strictly more senior" in problems and "NOPE" in problems and "unsupported designation CEO" in problems
    assert imp.hierarchy_problems({k: v for k, v in rows.items() if k in ("MED01", "A", "B")}, {"MED01", "A", "B"}) == []


def test_client_hierarchy_file_is_valid_and_has_no_cycles():
    """The owner's chart (2026-12-24) replaces the old heuristic proposal: 49 people, ZBH > RBH > ARBH > BH."""
    chart = imp.EMP / "client_hierarchy_2026-12-24.csv"
    if not chart.exists():  # personal data: kept out of Git, so a fresh checkout does not have it
        pytest.skip(f"{chart.name} is not on this computer")
    rows = {r["reg_code"]: r for r in csv.DictReader(open(chart, encoding="utf-8"))}
    assert len(rows) == 49
    assert {r["designation"] for r in rows.values()} == {"ZBH", "RBH", "ARBH", "BH"}
    for code, r in rows.items():
        boss = r["reports_to"]
        if r["designation"] == "BH":
            assert boss, f"{code}: a BH must report to someone"
        if boss:
            assert boss in rows, f"{code}: unknown manager {boss}"
            assert DESIGNATION_ROLE[rows[boss]["designation"]] == "MANAGER"
            assert DESIGNATION_RANK[rows[boss]["designation"]] < DESIGNATION_RANK[r["designation"]]
        seen, cur = set(), code
        while cur:
            assert cur not in seen, f"{code}: circular reporting line"
            seen.add(cur)
            cur = rows[cur]["reports_to"]
    assert sorted(c for c, r in rows.items() if not r["reports_to"]) == ["MED03", "MED09", "MED130", "MED46"]


def test_migration_creates_hierarchy_and_moves_customers_without_losing_history(db_session: Session, tmp_path, client):

    db = db_session
    n = next(_n) + 500
    for d in ("MD", "MR"):
        _designation(db, d)
    all_india, puri = _territory(db, "ALL INDIA"), _territory(db, "PURI")
    role = {r.code: r.id for r in db.query(Role).all()}
    admin = db.query(User).filter(User.registration_code == "MED01").first()
    if admin is None:
        admin = User(email="med01.dh@test.local", full_name="System Administrator", phone="9000000077", role_id=role["ADMIN"], hashed_password="x", is_active=True)
        admin.registration_code = "MED01"
        db.add(admin)
        db.flush()
    boss_code, mr_code = f"MED{8000 + n * 2}", f"MED{8001 + n * 2}"
    demo = User(email=f"dh.demo{n}@test.local", full_name="Demo Holder", phone=f"90100{n:05d}", role_id=role["MR"], hashed_password="x", is_active=True)
    demo.registration_code = f"MED{7000 + n}"
    db.add(demo)
    db.flush()
    chem = Chemist(code=f"CHM-DH-{n}", shop_name="DH Shop", contact_person="X", territory_id=_territory(db, "PURI").id, address="Puri", created_by=demo.id, created_at=datetime(2026, 1, 1))
    db.add(chem)
    db.flush()
    old = CustomerAssignment(customer_type="CHEMIST", chemist_id=chem.id, employee_id=demo.id, assigned_by=demo.id, assignment_source="ON_CREATE", is_active=True, created_by=demo.id)
    db.add(old)
    db.flush()
    full = tmp_path / "f.xlsx"
    rows = [_row("MED01", "MEDIATE HEALTHCARE", admin.phone or "9000000077"), _row(boss_code, "BOSS PERSON", f"98{n:08d}"), _row(mr_code, "FIELD PERSON", f"97{n:08d}")]
    for r in rows[1:]:
        r[HEADER.index("City")] = "PURI"
    _book(full, rows)
    hier = {
        "MED01": {"reg_code": "MED01", "designation": "ADMIN", "reports_to": "", "state": "ODISHA", "city": "", "area": ""},
        boss_code: {"reg_code": boss_code, "designation": "MD", "reports_to": "", "state": "ODISHA", "city": "PURI", "area": ""},
        mr_code: {"reg_code": mr_code, "designation": "MR", "reports_to": boss_code, "state": "ODISHA", "city": "PURI", "area": ""},
    }
    reassign = [{"from_user_reg_code": demo.registration_code, "to_reg_code": mr_code, "basis": "test"}]
    plan, h, entries, admin_row = imp.build_plan(db, str(full), str(full), hierarchy=hier, reassign_rows=reassign)
    assert plan["hierarchy_problems"] == [] and plan["designation_distribution"] == {"MD": 1, "MR": 1, "ADMIN": 1}
    plan["demo_users"] = [d for d in plan["demo_users"] if d["user_id"] == demo.id]
    assert plan["demo_users"][0]["reassign_to"] == mr_code and not plan["demo_users"][0]["blocked"]
    imp.execute(db, entries, plan, admin_row["id"])
    db.flush()
    db.expire_all()

    boss, mr = (db.query(User).filter(User.registration_code == c).one() for c in (boss_code, mr_code))
    assert boss.role.code == "MANAGER" and mr.role.code == "MR"
    assert boss.employee_profile.designation_status == "PROPOSED"
    mb = db.query(Mapping).filter(Mapping.employee_id == boss.id, Mapping.is_active == True).one()  # noqa: E712
    mm = db.query(Mapping).filter(Mapping.employee_id == mr.id, Mapping.is_active == True).one()  # noqa: E712
    assert mb.territory_id == all_india.id and mm.territory_id == puri.id and mm.manager_id == boss.id
    link = db.query(ManagerMRAssignment).filter(ManagerMRAssignment.mr_id == mr.id, ManagerMRAssignment.unassigned_at.is_(None)).one()
    assert link.manager_id == boss.id
    # customer moved with history: old row closed (kept), one new active row on the validated employee
    rows_ = db.query(CustomerAssignment).filter(CustomerAssignment.chemist_id == chem.id).all()
    assert sorted((r.employee_id, r.is_active) for r in rows_) == sorted([(demo.id, False), (mr.id, True)])
    assert db.get(Chemist, chem.id).created_by == demo.id
    # the service sees the new placement and the users response exposes it
    from app.modules.users.service import UserService
    resp = UserService(db).to_user_response(mr)
    assert resp.designation == "MR" and resp.hierarchy_territory == "PURI" and resp.current_manager.id == boss.id
    assert UserService(db).to_user_response(boss).designation == "MD"
