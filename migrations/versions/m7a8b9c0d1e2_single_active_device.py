"""single_active_device

Revision ID: m7a8b9c0d1e2
Revises: l6f7a8b9c0d1
Create Date: 2026-12-06 10:00:00.000000

Database-level guarantee for the single-active-device rule: a filtered unique index allows each user at
most ONE unrevoked mobile (device-bound) refresh token, so two simultaneous logins cannot both succeed.

Pre-step (data): users that currently hold several live mobile sessions (the previous policy allowed up to
3 for non-MR roles) keep only their most recently used session; the older ones are revoked, exactly what
the new policy requires. Only ``is_revoked`` changes; no rows are deleted. Expired-but-unrevoked mobile
tokens are revoked too, so they cannot hold the slot.

Downgrade drops the index only (revoked sessions stay revoked: users sign in again).
NOT YET APPLIED - awaiting owner approval.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "m7a8b9c0d1e2"
down_revision: str | Sequence[str] | None = "l6f7a8b9c0d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX_NAME = "uq_refresh_tokens_one_active_mobile"


def _has_index(table: str, name: str) -> bool:
    insp = sa.inspect(op.get_bind())
    return insp.has_table(table) and name in {i["name"] for i in insp.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("refresh_tokens"):
        return

    # 1. expired but unrevoked mobile tokens must not hold the slot
    bind.execute(
        sa.text(
            "UPDATE refresh_tokens SET is_revoked = :t "
            "WHERE is_revoked = :f AND device_id IS NOT NULL AND expires_at <= :now"
        ),
        {"t": True, "f": False, "now": _utcnow()},
    )

    # 2. several live mobile sessions per user: keep the most recently used, revoke the rest
    rows = bind.execute(
        sa.text(
            "SELECT id, user_id, last_used_at, created_at FROM refresh_tokens "
            "WHERE is_revoked = :f AND device_id IS NOT NULL"
        ),
        {"f": False},
    ).fetchall()
    by_user: dict[int, list] = {}
    for row in rows:
        by_user.setdefault(row.user_id, []).append(row)
    for user_rows in by_user.values():
        if len(user_rows) < 2:
            continue
        user_rows.sort(key=lambda r: (str(r.last_used_at or r.created_at or ""), r.id), reverse=True)
        for stale in user_rows[1:]:
            bind.execute(
                sa.text("UPDATE refresh_tokens SET is_revoked = :t WHERE id = :id"),
                {"t": True, "id": stale.id},
            )

    if not _has_index("refresh_tokens", INDEX_NAME):
        op.create_index(
            INDEX_NAME,
            "refresh_tokens",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_revoked = 0 AND device_id IS NOT NULL"),
            mssql_where=sa.text("is_revoked = 0 AND device_id IS NOT NULL"),
        )


def downgrade() -> None:
    if _has_index("refresh_tokens", INDEX_NAME):
        op.drop_index(INDEX_NAME, table_name="refresh_tokens")


def _utcnow():
    from datetime import UTC, datetime

    return datetime.now(UTC).replace(tzinfo=None)
