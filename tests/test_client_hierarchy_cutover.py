"""End-to-end rehearsal of scripts/client_hierarchy_cutover.py on a throw-away SQLite database.

The real cutover runs once against SQL Server after the owner approves the plan hash; this proves the write path
(execute) produces exactly the end state the read-only checks (verify) demand, and that a second dry run is empty.
"""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.db  # noqa: F401
from app.db.base import Base
from app.modules.customers.models import Chemist, CustomerAssignment
from app.modules.hierarchy.models import EmployeeTerritoryMapping
from app.modules.masters.models import Designation, TerritoryMaster
from app.modules.masters.seed import seed_masters
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User
from app.modules.users.seed import seed_database

_spec = importlib.util.spec_from_file_location(
    "client_hierarchy_cutover", Path(__file__).resolve().parent.parent / "scripts" / "client_hierarchy_cutover.py")
cut = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cut)

SRC = [  # ZBH > RBH > ARBH > BH, plus a BH directly under the RBH
    {"reg_code": "MED03", "name": "ASHA ZONAL", "designation": "ZBH", "reports_to": None, "hq": "Agra",
     "state_view": "Uttar Pradesh", "mobile": "9000000003"},
    {"reg_code": "MED50", "name": "RAVI REGIONAL", "designation": "RBH", "reports_to": "MED03", "hq": "Kanpur",
     "state_view": "Uttar Pradesh", "mobile": "9000000050"},
    {"reg_code": "MED70", "name": "ANIL AREA", "designation": "ARBH", "reports_to": "MED50", "hq": "Puri",
     "state_view": "Odisha", "mobile": "9000000070"},
    {"reg_code": "MED71", "name": "BINA FIELD", "designation": "BH", "reports_to": "MED70", "hq": "Gonda",
     "state_view": "Uttar Pradesh", "mobile": "9000000071"},
    {"reg_code": "MED72", "name": "CHAND FIELD", "designation": "BH", "reports_to": "MED50", "hq": "Agra",
     "state_view": "Uttar Pradesh", "mobile": "9000000072"},
]


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, autoflush=False)()
    seed_database(s, with_accounts=False)
    seed_masters(s)
    from seed import seed_territory_master

    seed_territory_master.run(s)
    roles = {r.code: r.id for r in s.query(Role)}

    def user(code, name, phone, role, email=None):
        u = User(email=email or f"{code.lower()}@seed.local", full_name=name, phone=phone, role_id=roles[role],
                 hashed_password="x", is_active=True)
        u.registration_code = code
        s.add(u)
        s.flush()
        s.add(EmployeeProfile(user_id=u.id, login_enabled=role == "ADMIN"))
        return u

    user("MED01", "ADMIN", "9000000001", "ADMIN")
    test_mgr = user("MED03", "Test Manager 02", "9111111103", "MANAGER", email="med03@mediate.com")
    ravi = user("MED50", "Ravi Regional", "9000000050", "MR")  # real, wrong role, name casing differs
    gone = user("MED60", "Left Company", "9000000060", "MR")   # real, not in the source
    s.add_all([ManagerMRAssignment(manager_id=test_mgr.id, mr_id=ravi.id),
               ManagerMRAssignment(manager_id=test_mgr.id, mr_id=gone.id)])
    terr = s.query(TerritoryMaster).filter(TerritoryMaster.name == "KANPUR").one()
    mr_des = s.query(Designation).filter(Designation.name == "MR").one()
    s.add(EmployeeTerritoryMapping(employee_id=ravi.id, territory_id=terr.id, manager_id=test_mgr.id,
                                   designation_id=mr_des.id, is_active=True, geofence_enabled=True))
    chem = Chemist(code="CH1", shop_name="Demo Chemist")
    s.add(chem)
    s.flush()
    s.add(CustomerAssignment(customer_type="CHEMIST", chemist_id=chem.id, employee_id=ravi.id, assigned_by=ravi.id))
    s.commit()
    yield s
    s.close()
    engine.dispose()


def test_apply_reaches_the_verified_end_state_and_a_second_run_is_empty(db):
    plan = cut.build_plan(db.connection(), SRC, [], {}, "deactivate", "keep")
    assert plan["held_for_owner"] == []
    assert [r["code"] for r in plan["ops"]["retire"]] == ["MED03", "MED60"]
    assert cut.verify(db.connection(), SRC, plan)  # not there yet

    done = cut.execute(db, plan, SRC)
    assert cut.verify(db.connection(), SRC, plan) == []
    db.commit()
    assert done["created"] == 4 and done["updated"] == 1 and done["retired"] == 2 and done["links_opened"] == 4

    old = db.query(User).filter(User.full_name == "Test Manager 02").one()
    assert (old.is_active, old.registration_code, old.email) == (False, None, "retired-test-med03@mediate.invalid")
    left = db.query(User).filter(User.full_name == "Left Company").one()
    assert (left.is_active, left.registration_code) == (False, "MED60")  # real person: code kept, row kept
    ravi = db.query(User).filter(User.registration_code == "MED50").one()
    assert ravi.role.code == "MANAGER" and ravi.full_name == "Ravi Regional"  # same name, casing left alone
    new_mapping = db.query(EmployeeTerritoryMapping).filter_by(employee_id=ravi.id, is_active=True).one()
    assert new_mapping.geofence_enabled is True  # prior flags carried over
    assert db.query(EmployeeTerritoryMapping).filter_by(employee_id=ravi.id).count() == 2  # history kept
    assert db.query(Chemist).one().is_deleted is True
    assert db.query(CustomerAssignment).one().unassigned_at is not None
    zbh = db.query(User).filter(User.registration_code == "MED03").one()
    assert zbh.email == "med03@mediate.com" and zbh.role.code == "MANAGER"
    assert db.query(User).filter(User.registration_code == "MED71").one().role.code == "MR"

    again = cut.build_plan(db.connection(), SRC, [], {}, "deactivate", "keep")
    ops = again["ops"]
    assert (ops["retire"], ops["create"], ops["close_link_ids"], ops["open_links"], ops["open_mappings"],
            ops["close_mapping_ids"], ops["revoke_sessions_of_role_changed"]) == ([], [], [], [], [], [], [])
    assert cut.verify(db.connection(), SRC) == []


def test_execute_refuses_when_the_database_drifted_after_the_plan(db):
    plan = cut.build_plan(db.connection(), SRC, [], {}, "deactivate", "keep")
    db.query(User).filter(User.registration_code == "MED60").one().is_active = False
    db.flush()
    with pytest.raises(RuntimeError, match="changed since the plan"):
        cut.execute(db, plan, SRC)
    db.rollback()
