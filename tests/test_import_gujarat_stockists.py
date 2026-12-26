"""scripts/import_gujarat_stockists.py on a throw-away SQLite database: plan, one-transaction write, visibility."""

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.db  # noqa: F401
from app.db.base import Base
from app.modules.customers.models import CustomerAssignment, Stockist
from app.modules.customers.service import CustomerService
from app.modules.masters.models import Area, City, State
from app.modules.notifications.models import Notification
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User
from app.modules.users.seed import seed_database
from scripts import import_gujarat_stockists as imp


@pytest.fixture
def engine():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    # Real transactions and savepoints on SQLite: the driver must not open or commit them by itself.
    @event.listens_for(eng, "connect")
    def _manual(dbapi_conn, _):
        dbapi_conn.isolation_level = None

    @event.listens_for(eng, "begin")
    def _begin(conn):
        conn.exec_driver_sql("BEGIN")

    Base.metadata.create_all(eng)
    with Session(eng, autoflush=False) as s:
        seed_database(s, with_accounts=False)
        roles = {r.code: r.id for r in s.query(Role)}
        ids = {}
        # MED01 admin; MED03 > MED08; MED44 = local staff under MED03; MED90 = an unrelated manager with MED91
        for code, role in (("MED01", "ADMIN"), ("MED03", "MANAGER"), ("MED08", "MANAGER"), ("MED44", "MR"),
                           ("MED90", "MANAGER"), ("MED91", "MR")):
            u = User(email=f"{code}@t.local", full_name=f"USER {code}", phone=f"90000000{code[3:]}", role_id=roles[role],
                     hashed_password="x", is_active=True, registration_code=code)
            s.add(u)
            s.flush()
            s.add(EmployeeProfile(user_id=u.id, login_enabled=True))
            ids[code] = u.id
        s.add_all([ManagerMRAssignment(manager_id=ids[m], mr_id=ids[e])
                   for m, e in (("MED03", "MED08"), ("MED03", "MED44"), ("MED90", "MED91"))])
        state = s.query(State).filter(State.name == "Gujarat").one_or_none() or State(name="Gujarat", code="GJ")
        s.add(state)
        s.flush()
        for name in imp.STOCKISTS:
            if name != "DAHOD":  # missing from the real master too
                city = City(state_id=state.id, name=name.title())
                s.add(city)
                s.flush()
                s.add_all([Area(city_id=city.id, name=name), Area(city_id=city.id, name=f"{name} STATION ROAD")])
        s.commit()
    yield eng
    eng.dispose()


def _user(s: Session, code: str) -> User:
    return s.query(User).filter(User.registration_code == code).one()


def _add_live(eng, name: str, city: str, holder: str | None = None) -> int:
    with Session(eng) as s:
        stk = Stockist(code="STK-X1", agency_name=name, area_id=s.query(Area).filter(Area.name == city).one().id)
        s.add(stk)
        s.flush()
        if holder:
            s.add(CustomerAssignment(customer_type="STOCKIST", stockist_id=stk.id, employee_id=_user(s, holder).id,
                                     assigned_by=_user(s, "MED01").id))
        s.commit()
        return stk.id


def _counts(eng) -> tuple[int, ...]:
    with Session(eng) as s:
        return tuple(s.query(m).count() for m in (Stockist, CustomerAssignment, City, Area, Notification))


def test_the_list_is_9_plus_17():
    names = [(n, c) for c, ns in imp.STOCKISTS.items() for n in ns]
    assert len(names) == len(set(names)) == 26
    assert sum(imp.assignee_code(c) == "MED08" for _, c in names) == 9
    assert sum(imp.assignee_code(c) == "MED03" for _, c in names) == 17


def test_dry_run_writes_nothing_and_holds_the_missing_city(engine):
    before = _counts(engine)
    plan = imp.read_plan(engine, False)
    assert _counts(engine) == before
    assert plan["held_for_owner"] == ["city DAHOD: 0 matching cities and 0 city-level areas in the master"]
    assert [r["name"] for r in plan["rows"] if r["action"] == "HELD"] == ["GUJARAT PHARMA"]
    assert "DRY RUN" in imp.render(plan)
    with pytest.raises(RuntimeError, match="held"):
        imp.apply_plan(engine, plan)
    assert _counts(engine) == before


def test_apply_assigns_9_and_17_with_the_right_visibility_and_a_second_run_adds_nothing(engine):
    done, bad = imp.apply_plan(engine, imp.read_plan(engine, True))
    assert bad == [] and dict(done) == {"cities": 1, "created": 26, "assigned": 26}

    with Session(engine) as s:
        seen = {c: {x.agency_name for x in CustomerService(s).list_stockists(_user(s, c), limit=200)}
                for c in ("MED01", "MED03", "MED08", "MED44", "MED90", "MED91")}
        assert seen["MED08"] == set(imp.STOCKISTS["AHMEDABAD"])
        assert seen["MED03"] == seen["MED01"] == {n for ns in imp.STOCKISTS.values() for n in ns}
        assert seen["MED44"] == seen["MED90"] == seen["MED91"] == set()
        by_holder = [a.employee_id for a in s.query(CustomerAssignment).filter(CustomerAssignment.is_active == True)]  # noqa: E712
        assert by_holder.count(_user(s, "MED08").id) == 9 and by_holder.count(_user(s, "MED03").id) == 17
        stk = s.query(Stockist).filter(Stockist.agency_name == "GUJARAT PHARMA").one()
        assert (stk.area.name, stk.area.city.name) == ("DAHOD", "DAHOD")
        assert {stk.phone, stk.contact_person, stk.dl_number, stk.gstin, stk.address, stk.pincode, stk.latitude,
                stk.territory_id} == {None}
        assert s.query(Notification).filter(Notification.user_id == _user(s, "MED08").id).count() == 9

    before = _counts(engine)
    again = imp.read_plan(engine, False)
    assert again["held_for_owner"] == [] and {r["action"] for r in again["rows"]} == {"ALREADY DONE"}
    done, bad = imp.apply_plan(engine, again)
    assert (dict(done), bad) == ({}, []) and _counts(engine) == before


def test_a_failed_check_or_an_error_half_way_leaves_nothing_behind(engine, monkeypatch):
    before, plan = _counts(engine), imp.read_plan(engine, True)
    with monkeypatch.context() as m:
        m.setattr(imp, "verify", lambda db: ["wrong"])
        assert imp.apply_plan(engine, plan)[1] == ["wrong"]
    assert _counts(engine) == before

    real, calls = CustomerService.create_stockist, []

    def breaks_at_ten(self, payload, user):
        calls.append(1)
        if len(calls) == 10:
            raise RuntimeError("connection lost")
        return real(self, payload, user)

    monkeypatch.setattr(CustomerService, "create_stockist", breaks_at_ten)
    with pytest.raises(RuntimeError, match="connection lost"):
        imp.apply_plan(engine, plan)
    assert _counts(engine) == before


def test_existing_stockist_is_reused_whatever_its_case_or_punctuation(engine):
    sid = _add_live(engine, "K Chimanlal", "AHMEDABAD")
    plan = imp.read_plan(engine, True)
    row = next(r for r in plan["rows"] if r["name"] == "K. CHIMANLAL")
    assert (row["action"], row["stockist_id"]) == ("ASSIGN EXISTING", sid)
    done, bad = imp.apply_plan(engine, plan)
    assert bad == [] and (done["created"], done["assigned"]) == (25, 26)
    with Session(engine) as s:
        assert s.get(Stockist, sid).agency_name == "K Chimanlal"


@pytest.mark.parametrize(("name", "city", "holder", "message"), [
    ("ARIHANT", "JAMNAGAR", "MED44", "already assigned to MED44"),   # never reassigned silently
    ("Arihant Medical Agencies", "JAMNAGAR", None, "possible duplicate"),
    ("ARIHANT", "SURAT", None, "possible duplicate"),                # same name in another city
])
def test_conflicts_are_held_for_the_owner(engine, name, city, holder, message):
    _add_live(engine, name, city, holder)
    plan = imp.read_plan(engine, True)
    assert len(plan["held_for_owner"]) == 1 and message in plan["held_for_owner"][0]
    assert [r["name"] for r in plan["rows"] if r["action"] == "HELD"] == ["ARIHANT"]


def test_similar_deleted_stockists_are_only_reported(engine):
    sid = _add_live(engine, "Arihant Medical Agencies #12", "JAMNAGAR")
    with Session(engine) as s:
        s.get(Stockist, sid).is_deleted = True
        s.commit()
    plan = imp.read_plan(engine, True)
    row = next(r for r in plan["rows"] if r["name"] == "ARIHANT")
    assert plan["held_for_owner"] == [] and row["action"] == "CREATE + ASSIGN" and len(row["similar_deleted"]) == 1


def test_a_changed_reporting_line_is_held(engine):
    with Session(engine) as s:
        link = s.query(ManagerMRAssignment).filter(ManagerMRAssignment.mr_id == _user(s, "MED08").id).one()
        link.is_active = False
        s.commit()
    assert "MED08 does not report to MED03" in imp.read_plan(engine, True)["held_for_owner"][0]
