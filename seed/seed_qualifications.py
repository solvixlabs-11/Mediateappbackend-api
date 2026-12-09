"""Seeder for the Qualification master (own table, rows from seed/data/qualifications.json)."""

from sqlalchemy.orm import Session

from app.modules.masters.models import Qualification
from seed.base import SeedResult, sync_dedicated_master


def run(session: Session, dev: bool = False) -> SeedResult:
    return sync_dedicated_master(session, Qualification, "qualifications.json", "qualifications", prune=True)
