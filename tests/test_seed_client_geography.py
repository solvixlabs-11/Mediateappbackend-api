"""The client geography seeder is opt-in, dry-run by default, hash-gated and idempotent."""

import pytest
from sqlalchemy import func, select

from app.modules.masters.models import Area, City, MasterItem, State
from seed import seed_all, seed_client_geography


@pytest.fixture(autouse=True)
def _reset_hash():
    seed_client_geography.PLAN_HASH = None
    yield
    seed_client_geography.PLAN_HASH = None


def _counts(db):
    n = lambda m: db.execute(select(func.count()).select_from(m)).scalar()  # noqa: E731
    return n(State), n(City), n(Area), db.execute(
        select(func.count()).select_from(MasterItem).where(MasterItem.type == "DISTRICT")).scalar()


def test_not_in_default_registry():
    assert "client_geography" not in {name for name, _, _ in seed_all.SEEDERS}
    assert "client_geography" in {name for name, _, _ in seed_all.OPT_IN_SEEDERS}


def test_dry_run_writes_nothing(db_session):
    before = _counts(db_session)
    res = seed_client_geography.run(db_session)
    db_session.rollback()
    assert res.created == 0
    assert _counts(db_session) == before


def test_wrong_hash_is_refused(db_session):
    before = _counts(db_session)
    seed_client_geography.PLAN_HASH = "0" * 64
    with pytest.raises(RuntimeError):
        seed_client_geography.run(db_session)
    assert _counts(db_session) == before


def test_apply_with_exact_hash_then_idempotent(db_session):
    from scripts import import_geography as geo

    plan = geo.compute_plan(db_session)
    seed_client_geography.PLAN_HASH = plan["hash"]
    res = seed_client_geography.run(db_session)  # flushed only; rolled back below so other tests see a clean DB
    states, cities, areas, districts = _counts(db_session)
    assert res.created > 0 and states >= 36 and cities > 400 and areas > 1000 and districts == 110
    orphans = db_session.execute(
        select(func.count()).select_from(Area).outerjoin(City, Area.city_id == City.id).where(City.id.is_(None))).scalar()
    assert orphans == 0
    # second pass: nothing left to insert
    again = geo.compute_plan(db_session)
    assert not any(o["op"] == "insert" for k in ("state_ops", "dist_ops", "city_ops", "area_ops") for o in again[k])
    db_session.rollback()
