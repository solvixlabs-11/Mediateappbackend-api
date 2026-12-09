"""Seeder for the Specialization master (own table, rows from seed/data/specialities.json)."""

from sqlalchemy.orm import Session

from app.modules.masters.models import Specialization
from seed.base import SeedResult, sync_dedicated_master


def run(session: Session, dev: bool = False) -> SeedResult:
    return sync_dedicated_master(session, Specialization, "specialities.json", "specialities", prune=True)
