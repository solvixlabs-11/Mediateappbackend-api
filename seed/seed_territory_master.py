"""Seeder for Territory Master (own table ``territory_masters``; rows from seed/data/territory_master.json)."""

from sqlalchemy.orm import Session

from app.modules.masters.models import TerritoryMaster
from seed.base import SeedResult, load_json

FIELDS = ("name", "remarks", "is_pool", "ref_unique_code", "sort_order")


def run(session: Session, dev: bool = False) -> SeedResult:
    result = SeedResult(name="territory_master")
    for row in load_json("territory_master.json"):
        existing = session.query(TerritoryMaster).filter(TerritoryMaster.code == row["code"]).first()
        if not existing:
            session.add(TerritoryMaster(**{"code": row["code"], **{f: row[f] for f in FIELDS}}))
            result.created += 1
            continue
        changed = False
        for field in FIELDS:
            if getattr(existing, field) != row[field]:
                setattr(existing, field, row[field])
                changed = True
        if existing.is_deleted:
            existing.is_deleted = False
            existing.is_active = True
            changed = True
        if changed:
            result.updated += 1
        else:
            result.unchanged += 1
    session.flush()
    return result
