"""Real-employee migration: read-only plan, safe demo replacement, resigned accounts cannot sign in."""

import itertools
from datetime import datetime

import openpyxl
import pytest
from sqlalchemy.orm import Session

from app.modules.auth.models import RefreshToken
from app.modules.common.models import AuditLog
from app.modules.masters.models import State
from app.modules.users.models import EmployeeProfile, Role, User
from scripts import import_employees as imp
from tests.auth_helpers import device_for

_seq = itertools.count(1)

HEADER = ["Reg.Code", "Name", "Mob. No.", "Email Address", "PAN Number", "UAN Number", "ESIC Number", "Driving Licence Number",
          "Alternative Mobile Number", "Contact Person Name", "D.O.B", "Aadhar No.", "D.O.J", "Delay Days", "Add1", "Add2", "Add3",
          "PinCode", "Area", "City", "District", "State", "StateCode", "A/C No.", "Name1", "Branch Name", "PAN No.", "HQ Allowance",
          "Ex Allowance", "OS Allowance", "Salary", "Mobile Exp.", "Internet Exp.", "Per KM.", "RESG. DATE", "IS DEACTIVATED",
          "IsApproved", "GUID"]


def _row(code, name, mobile, resg=None, state="ORISSA"):
    r = dict.fromkeys(HEADER)
    r.update({"Reg.Code": code, "Name": name, "Mob. No.": mobile, "Delay Days": 0, "Area": "X", "City": "PURI", "District": "PURI",
              "State": state, "HQ Allowance": 0, "Ex Allowance": 0, "OS Allowance": 0, "Salary": 0, "Mobile Exp.": 0,
              "Internet Exp.": 0, "Per KM.": 0, "RESG. DATE": resg, "IS DEACTIVATED": resg is not None, "IsApproved": 0})
    return [r[h] for h in HEADER]


def _book(path, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(HEADER)
    for r in rows:
        ws.append(r)
    wb.save(path)


@pytest.fixture
def world(db_session: Session, tmp_path):
    # the shared in-memory test DB keeps rows from earlier tests; the re-import guard would (correctly) see them as a prior import
    db_session.query(AuditLog).filter(AuditLog.action == imp.IMPORT_AUDIT).delete()
    role = {r.code: r.id for r in db_session.query(Role).all()}
    admin = db_session.query(User).filter(User.registration_code == "MED01").first()
    if admin is None:
        admin = User(email="med01.admin@test.local", full_name="System Administrator", phone="9000000001", role_id=role["ADMIN"],
                     hashed_password="x", is_active=True)
        admin.registration_code = "MED01"
        db_session.add(admin)
        db_session.flush()
    if not db_session.query(State).filter(State.code == "OD").first():
        db_session.add(State(name="Odisha", code="OD"))  # the State master the spelling fix resolves against
    n = next(_seq)
    codes = {"act": f"MED{9000 + n * 2}", "res": f"MED{9001 + n * 2}"}
    mob = {"demo": f"90000{n:05d}", "act": f"98{n:08d}", "res": f"97{n:08d}"}
    demo = User(email=f"demo.holder{n}@test.local", full_name="Test MR 99", phone=mob["demo"], role_id=role["MR"],
                hashed_password="x", is_active=True)
    demo.registration_code = codes["act"]
    db_session.add(demo)
    db_session.flush()
    db_session.add(EmployeeProfile(user_id=demo.id, login_enabled=True))
    db_session.add(RefreshToken(user_id=demo.id, token_hash="t" * 64, family_id="f" * 36, expires_at=datetime(2999, 1, 1), device_id="d"))
    db_session.flush()
    full, active = tmp_path / "full.xlsx", tmp_path / "active.xlsx"
    admin_row = _row("MED01", "MEDIATE HEALTHCARE", admin.phone or "9000000001")
    act = _row(codes["act"], "REAL ACTIVE  \t PERSON", mob["act"])
    res = _row(codes["res"], "FORMER PERSON", mob["res"], resg=datetime(2025, 3, 8))
    _book(full, [admin_row, act, res])
    _book(active, [admin_row, act])
    return db_session, str(full), str(active), admin, demo, codes, mob


def test_plan_is_read_only_and_deterministic(world):
    db, full, active, admin, demo, codes, mob = world
    before = db.query(User).count()
    p1, h1, _, _ = imp.build_plan(db, full, active)
    _, h2, _, _ = imp.build_plan(db, full, active)
    assert h1 == h2 and db.query(User).count() == before
    actions = {e["reg_code"]: e["action"] for e in p1["employees"]}
    assert actions == {"MED01": "KEEP_ADMIN_UNTOUCHED", codes["act"]: "CREATE_ACTIVE_EMPLOYEE", codes["res"]: "CREATE_FORMER_EMPLOYEE_RECORD"}
    assert any(d["user_id"] == demo.id and d["action"] == "DEACTIVATE_AND_RELEASE_CODE" for d in p1["demo_users"])


def test_execute_replaces_demo_keeps_admin_and_blocks_resigned_login(world, client):
    db, full, active, admin, demo, codes, mob = world
    admin_snapshot = (admin.is_active, admin.registration_code, admin.full_name, admin.phone)
    plan, _, entries, admin_row = imp.build_plan(db, full, active)
    plan["demo_users"] = [d for d in plan["demo_users"] if d["user_id"] == demo.id]  # other seeded accounts are not part of this test
    imp.execute(db, entries, plan, admin_row["id"])
    db.flush()
    db.expire_all()

    # MED01 untouched
    a = db.get(User, admin.id)
    assert (a.is_active, a.registration_code, a.full_name, a.phone) == admin_snapshot
    # demo user: deactivated, code released, history row (the user itself) still exists, tokens revoked
    d = db.get(User, demo.id)
    assert d is not None and d.is_active is False and d.registration_code is None
    assert all(t.is_revoked for t in db.query(RefreshToken).filter(RefreshToken.user_id == demo.id))
    # the code now belongs to the real, active employee; name whitespace cleaned; default role is MR
    emp = db.query(User).filter(User.registration_code == codes["act"]).one()
    assert emp.is_active and emp.full_name == "REAL ACTIVE PERSON" and emp.role.code == "MR"
    assert emp.employee_profile.login_enabled and emp.employee_profile.state == "Odisha"  # spelling variant normalised via the master
    # former employee: inactive, sign-in disabled, resignation date kept
    f = db.query(User).filter(User.registration_code == codes["res"]).one()
    assert not f.is_active and not f.employee_profile.login_enabled and f.employee_profile.resignation_date == "2025-03-08"

    ok = client.post("/api/v1/auth/login", json={"reg_code": codes["act"], "mobile": mob["act"], "device": device_for(emp.email)})
    assert ok.status_code == 200, ok.text
    gone = client.post("/api/v1/auth/login", json={"reg_code": codes["res"], "mobile": mob["res"], "device": device_for(f.email)})
    assert gone.status_code in (401, 403)
    old = client.post("/api/v1/auth/login", json={"reg_code": codes["act"], "mobile": mob["demo"], "device": device_for(demo.email)})
    assert old.status_code in (401, 403)


def test_users_list_resigned_filter(world, client):
    db, full, active, admin, demo, codes, mob = world
    plan, _, entries, admin_row = imp.build_plan(db, full, active)
    plan["demo_users"] = [d for d in plan["demo_users"] if d["user_id"] == demo.id]  # other seeded accounts are not part of this test
    imp.execute(db, entries, plan, admin_row["id"])
    db.flush()
    from app.modules.users.repository import UserRepository

    repo = UserRepository(db)
    only = {u.registration_code for u in repo.list_users(resigned=True, limit=500)}
    rest = {u.registration_code for u in repo.list_users(resigned=False, limit=500)}
    assert codes["res"] in only and codes["res"] not in rest and codes["act"] in rest and codes["act"] not in only
    assert repo.count_users(resigned=True) == len(only)


def test_blocked_when_demo_user_holds_customer_assignments(world):
    db, full, active, admin, demo, codes, mob = world
    plan, _, entries, admin_row = imp.build_plan(db, full, active)
    plan["demo_users"] = [d for d in plan["demo_users"] if d["user_id"] == demo.id]
    plan["demo_users"][0]["blocked"] = True
    with pytest.raises(RuntimeError):
        imp.execute(db, entries, plan, admin_row["id"])
    assert db.get(User, demo.id).is_active is True


def test_former_employee_without_resignation_date_is_listed_as_former(world):
    db, full, active, admin, demo, codes, mob = world
    from app.modules.users.repository import UserRepository

    role = db.query(Role).filter(Role.code == "MR").one()
    u = User(email="nodate.former@test.local", full_name="No Date Former", phone="9111100099", role_id=role.id, hashed_password="x", is_active=False)
    u.registration_code = "MED9899"
    db.add(u)
    db.flush()
    db.add(EmployeeProfile(user_id=u.id, login_enabled=False))
    db.flush()
    repo = UserRepository(db)
    assert "MED9899" in {x.registration_code for x in repo.list_users(resigned=True, limit=500)}
    assert "MED9899" not in {x.registration_code for x in repo.list_users(resigned=False, limit=500)}
