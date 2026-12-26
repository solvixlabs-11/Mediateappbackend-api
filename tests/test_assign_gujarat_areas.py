"""scripts/assign_gujarat_areas.py on a throw-away SQLite database."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.db  # noqa: F401
from app.db.base import Base
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.employee_areas.service import active_assigned_area_ids
from app.modules.masters.models import Area, City, District, State
from app.modules.users.models import Role, User
from app.modules.users.seed import seed_database
from scripts import assign_gujarat_areas as job

# city -> (district, number of areas); Surat is misfiled exactly as in the real master
CITIES = {"Ahmedabad": ("AHMADABAD", 250), "AHEMDABAD": ("AHMADABAD", 2), "CHIKALI": ("AHMADABAD", 1),
          "Surat": ("AHMADABAD", 3), "RAJKOT": ("RAJKOT", 4)}


@pytest.fixture
def engine():
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    with Session(eng, autoflush=False) as s:
        seed_database(s, with_accounts=False)
        roles = {r.code: r.id for r in s.query(Role)}
        for code, role in (("MED01", "ADMIN"), ("MED03", "MANAGER"), ("MED08", "MANAGER")):
            s.add(User(email=f"{code}@t.local", full_name=code, phone=f"90000000{code[3:]}", role_id=roles[role],
                       hashed_password="x", is_active=True, registration_code=code))
        for m in (Area, City, District, State):  # start from an empty geography
            s.query(m).delete()
        guj, other = State(name="Gujarat", code="GJ"), State(name="Goa", code="GA")
        s.add_all([guj, other])
        s.flush()
        ds = {n: District(state_id=guj.id, name=n) for n in ("AHMADABAD", "SURAT", "RAJKOT")}
        s.add_all(ds.values())
        s.flush()
        for name, (district, n) in CITIES.items():
            city = City(state_id=guj.id, name=name, district_id=ds[district].id)
            s.add(city)
            s.flush()
            s.add_all([Area(city_id=city.id, name=f"{name} {i}") for i in range(n)])
        goa = City(state_id=other.id, name="Panaji")
        s.add(goa)
        s.flush()
        s.add(Area(city_id=goa.id, name="Panaji 0"))
        s.commit()
    yield eng
    eng.dispose()


def _cities_of(eng, code: str) -> dict[str, int]:
    with Session(eng) as s:
        ids = active_assigned_area_ids(s, s.query(User).filter(User.registration_code == code).one().id)
        out: dict[str, int] = {}
        for (name,) in s.query(City.name).join(Area, Area.city_id == City.id).filter(Area.id.in_(ids)):
            out[name] = out.get(name, 0) + 1
        return out


def test_dry_run_writes_nothing(engine):
    plan = job.read_plan(engine)
    assert not plan["held_for_owner"] and len(plan["move_cities"]) == 1
    assert plan["plan_sha256"] in job.render(plan) and "CHIKALI" in job.render(plan, full=True)
    with Session(engine) as s:
        assert s.query(EmployeeAreaAssignment).count() == 0


def test_apply_gives_each_person_the_right_cities_and_is_repeatable(engine):
    _, bad = job.apply_plan(engine, job.read_plan(engine))
    assert bad == []
    assert _cities_of(engine, "MED03") == {n: c for n, (_, c) in CITIES.items()}
    assert _cities_of(engine, "MED08") == {"Ahmedabad": 250, "AHEMDABAD": 2}
    with Session(engine) as s:
        surat = s.query(City).filter(City.name == "Surat").one()
        assert s.get(District, surat.district_id).name == "SURAT"
    again = job.read_plan(engine)
    assert not again["move_cities"] and not any(p["add"] for p in again["people"].values())


def test_failed_check_rolls_everything_back(engine, monkeypatch):
    monkeypatch.setattr(job, "verify", lambda db, plan: ["problem"])
    _, bad = job.apply_plan(engine, job.read_plan(engine))
    assert bad == ["problem"]
    with Session(engine) as s:
        assert s.query(EmployeeAreaAssignment).count() == 0
    assert len(job.read_plan(engine)["move_cities"]) == 1


def test_missing_person_is_held(engine):
    with Session(engine) as s:
        s.query(User).filter(User.registration_code == "MED08").one().is_active = False
        s.commit()
    plan = job.read_plan(engine)
    assert plan["held_for_owner"] == ["MED08 is not an active MANAGER"]
    with pytest.raises(RuntimeError):
        job.apply_plan(engine, plan)
