"""The real-locations seeder: adds 36 HQ territories once, is safe to re-run and leaves demo data alone."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.modules.masters.models import Area, State
from app.modules.territories.models import Territory, TerritoryArea
from seed import seed_real_locations
from seed.base import load_json


def test_seed_creates_every_hq_territory_with_its_state(db_session: Session) -> None:
    demo_before = db_session.query(Territory).filter(Territory.code.like("T-%")).count()
    seed_real_locations.run(db_session)
    data = load_json("real_locations.json")

    assert len(data["territories"]) == 36
    for spec in data["territories"]:
        t = db_session.query(Territory).filter(Territory.code == spec["code"]).one()
        assert t.is_active and not t.is_deleted
        assert t.state is not None and t.state.code == spec["state_code"]
    for code in ("OD", "CG", "JH", "GJ", "MH", "UP"):
        assert db_session.query(State).filter(State.code == code).count() == 1
    assert db_session.query(Territory).filter(Territory.code.like("T-%")).count() == demo_before


def test_seed_links_named_areas_to_their_territory(db_session: Session) -> None:
    seed_real_locations.run(db_session)
    db_session.expire_all()
    ahmedabad = db_session.query(Territory).filter(Territory.code == "GJ-AHMEDABAD").one()
    names = {a.name for a in ahmedabad.areas}
    assert {"Navrangpura", "Satellite", "Maninagar"} <= names


def test_second_run_changes_nothing(db_session: Session) -> None:
    seed_real_locations.run(db_session)
    counts = (
        db_session.query(Territory).count(),
        db_session.query(State).count(),
        db_session.query(Area).count(),
        db_session.query(TerritoryArea).count(),
    )
    again = seed_real_locations.run(db_session)
    assert again.created == 0 and again.updated == 0
    assert counts == (
        db_session.query(Territory).count(),
        db_session.query(State).count(),
        db_session.query(Area).count(),
        db_session.query(TerritoryArea).count(),
    )
