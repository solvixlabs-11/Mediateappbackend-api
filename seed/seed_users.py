"""Seeder for user accounts: exactly the approved mock set (1 Admin, 4 Managers, 10 MRs).

The accounts themselves are defined once, in ``app.modules.users.seed`` (``MOCK_ACCOUNTS``). Running this
seeder again never creates duplicates; it only restores the approved values and manager assignments.
"""

from sqlalchemy.orm import Session

from app.modules.users.seed import seed_mock_accounts
from seed.base import SeedResult


def run(session: Session, dev: bool = False) -> SeedResult:  # noqa: ARG001 - same signature as every seeder
    result = SeedResult(name="users")
    stats = seed_mock_accounts(session)
    result.created = stats["created"]
    result.updated = stats["updated"]
    result.unchanged = stats["unchanged"]
    session.flush()
    return result
