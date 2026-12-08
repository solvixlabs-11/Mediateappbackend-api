"""Seeder for the real HQ locations taken from the employee export.

Data: ``seed/data/real_locations.json`` (states, one territory per HQ city, a few named areas).

Safe to run any number of times:
* only ADDS what is missing (matched by code / name); a second run reports everything as unchanged;
* never deletes anything and never touches the demo territories (codes ``T-...``);
* a soft-deleted row with the same key is restored instead of duplicated.

Run on its own:
    python -m seed.seed_all --only real_locations
"""

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.modules.masters.models import Area, City, State
from app.modules.territories.models import Territory, TerritoryArea
from seed.base import SeedResult, load_json


def _restore(row) -> bool:
    """Bring back a soft-deleted row; True when something changed."""
    if row.is_deleted or not row.is_active:
        row.is_deleted = False
        row.is_active = True
        return True
    return False


def _state(session: Session, code: str, name: str, result: SeedResult) -> State:
    row = (
        session.query(State)
        .filter((func.upper(State.code) == code.upper()) | (func.lower(State.name) == name.lower()))
        .first()
    )
    if row is None:
        row = State(code=code, name=name, is_active=True)
        session.add(row)
        session.flush()
        result.created += 1
    elif _restore(row):
        result.updated += 1
    else:
        result.unchanged += 1
    return row


def _city(session: Session, name: str, state: State, result: SeedResult) -> City:
    row = (
        session.query(City)
        .filter(City.state_id == state.id, func.lower(City.name) == name.lower())
        .first()
    )
    if row is None:
        row = City(name=name, state_id=state.id, is_active=True)
        session.add(row)
        session.flush()
        result.created += 1
    elif _restore(row):
        result.updated += 1
    else:
        result.unchanged += 1
    return row


def _territory(session: Session, spec: dict, state: State, result: SeedResult) -> Territory:
    row = session.query(Territory).filter(Territory.code == spec["code"]).first()
    if row is None:
        row = Territory(
            code=spec["code"],
            name=spec["name"],
            headquarters=spec["headquarters"],
            state_id=state.id,
            description="HQ territory (employee list)",
            is_active=True,
        )
        session.add(row)
        session.flush()
        result.created += 1
        return row
    changed = _restore(row)
    # fill gaps only; a name/HQ edited later in the web admin is left as the admin set it
    if row.state_id is None:
        row.state_id = state.id
        changed = True
    if changed:
        result.updated += 1
    else:
        result.unchanged += 1
    return row


def _area(session: Session, spec: dict, city: City, result: SeedResult) -> Area:
    row = (
        session.query(Area)
        .filter(Area.city_id == city.id, func.lower(Area.name) == spec["name"].lower())
        .first()
    )
    if row is None:
        row = Area(name=spec["name"], city_id=city.id, pincode=spec.get("pincode"), is_active=True)
        session.add(row)
        session.flush()
        result.created += 1
        return row
    changed = _restore(row)
    if not row.pincode and spec.get("pincode"):
        row.pincode = spec["pincode"]
        changed = True
    if changed:
        result.updated += 1
    else:
        result.unchanged += 1
    return row


def _link(session: Session, territory: Territory, area: Area, result: SeedResult) -> None:
    row = (
        session.query(TerritoryArea)
        .filter(TerritoryArea.territory_id == territory.id, TerritoryArea.area_id == area.id)
        .first()
    )
    if row is None:
        session.add(TerritoryArea(territory_id=territory.id, area_id=area.id, is_active=True))
        result.created += 1
    elif _restore(row):
        result.updated += 1
    else:
        result.unchanged += 1


def run(session: Session, dev: bool = False) -> SeedResult:
    result = SeedResult(name="real_locations")
    data = load_json("real_locations.json")

    states = {s["code"]: _state(session, s["code"], s["name"], result) for s in data["states"]}

    territories: dict[str, Territory] = {}
    for spec in data["territories"]:
        state = states[spec["state_code"]]
        _city(session, spec["headquarters"], state, result)  # the HQ city also becomes a City master
        territories[spec["code"]] = _territory(session, spec, state, result)

    for spec in data["areas"]:
        city = _city(session, spec["city"], states[spec["state_code"]], result)
        area = _area(session, spec, city, result)
        if spec.get("territory_code"):
            _link(session, territories[spec["territory_code"]], area, result)

    session.flush()
    return result
