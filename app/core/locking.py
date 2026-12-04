"""Row locks that serialize concurrent writes for the same user or record.

`SELECT ... FOR UPDATE` (SQL Server: UPDLOCK) makes a second concurrent request wait until the first commits, so
"check, then insert" rules (one check-in per day, no overlapping leave, decide a request only once) hold under
parallel requests without a schema change. SQLite ignores the hint; its writer lock gives no such guarantee,
so these races can only be proven on the production database engine.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.modules.users.models import User


def lock_user(db: Session, user_id: int) -> None:
    """Hold the user's row until the surrounding transaction ends."""
    db.query(User.id).filter(User.id == user_id).with_for_update().first()


def lock_row[T](db: Session, model: type[T], row_id: int) -> T | None:
    """Re-read one row with a lock so a status check and the update that follows cannot interleave."""
    return db.query(model).filter(model.id == row_id).with_for_update().first()  # type: ignore[attr-defined]
