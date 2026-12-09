"""Seeder for the Designation master (own table, rows from seed/data/designations.json)."""

from sqlalchemy.orm import Session

from app.modules.masters.models import Designation
from seed.base import SeedResult, sync_dedicated_master


def run(session: Session, dev: bool = False) -> SeedResult:
    return sync_dedicated_master(session, Designation, "designations.json", "designations", prune=True)
