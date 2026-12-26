"""notification_core

Revision ID: g3c4d5e6f7a8
Revises: f2b3c4d5e6a7
Create Date: 2026-12-24 21:00:00.000000

Applied to the development database mediate_mr_db on 2026-12-24 with the owner's approval, after a verified backup.
The backend from 2026-12-24 on needs it: without these columns the notification inbox fails.

No existing row is deleted or rewritten: read state, dates, the historical duplicate broadcast and the rows of
inactive users stay as they are.

1. ``notifications``: title varchar(150) -> nvarchar(500) and body varchar(max) -> nvarchar(max), for Hindi; new
   NULLABLE columns dedupe_key, hidden_at, broadcast_id; indexes ux_notifications_user_dedupe (unique, only where
   dedupe_key is set, so old rows can never violate it), ix_notifications_inbox, ix_notifications_broadcast_id.
2. ``device_tokens``: new NULLABLE columns session_id, device_id, deactivated_at, deactivated_reason.
3. New tables ``notification_broadcasts`` and ``notification_deliveries``.

Every step checks first, so a partly applied run can be repeated. On SQL Server the whole migration is one
transaction: an error leaves the database exactly as it was.

Going back: the previous backend version works on this schema, so returning to it needs no downgrade. The downgrade
exists for test databases. It refuses to run while announcements or delivery records exist (it would delete them),
and it leaves title and body as nvarchar, because converting them back would destroy Hindi text.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "g3c4d5e6f7a8"
down_revision: str | Sequence[str] | None = "f2b3c4d5e6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TABLES = ("notification_broadcasts", "notification_deliveries")
BROADCAST_FK = "fk_notifications_broadcast_id_notification_broadcasts"
TOKEN_COLUMNS = (
    ("session_id", sa.String(36)),
    ("device_id", sa.String(64)),
    ("deactivated_at", sa.DateTime()),
    ("deactivated_reason", sa.String(30)),
)


def _insp():
    return sa.inspect(op.get_bind())


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _columns(table: str) -> dict[str, sa.types.TypeEngine]:
    return {c["name"]: c["type"] for c in _insp().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {ix["name"] for ix in _insp().get_indexes(table)}


def _key_type(table: str) -> sa.types.TypeEngine:
    """Type of the table's id: SQL Server refuses a foreign key between INT and BIGINT."""
    return sa.BigInteger() if isinstance(_columns(table)["id"], sa.BigInteger) else sa.Integer()


def upgrade() -> None:
    if "notification_broadcasts" not in _insp().get_table_names():
        op.create_table(
            "notification_broadcasts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("client_uuid", sa.String(36), nullable=False),
            sa.Column("sender_id", _key_type("users"),
                      sa.ForeignKey("users.id", name="fk_notification_broadcasts_sender_id_users"), nullable=False),
            sa.Column("audience_type", sa.String(20), nullable=False),
            sa.Column("audience_value", sa.String(50), nullable=True),
            sa.Column("title", sa.Unicode(300), nullable=False),
            sa.Column("body", sa.UnicodeText(), nullable=False),
            sa.Column("category", sa.String(50), nullable=False),
            sa.Column("is_important", sa.Boolean(), nullable=False, server_default=sa.text("0")),
            sa.Column("recipient_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    if "ux_notification_broadcasts_sender_uuid" not in _indexes("notification_broadcasts"):
        op.create_index("ux_notification_broadcasts_sender_uuid", "notification_broadcasts",
                        ["sender_id", "client_uuid"], unique=True)

    have = _columns("notifications")
    if not _is_sqlite():  # SQLite stores any text in any text column, and cannot alter a column's type
        for name, old, new in (("title", sa.String(150), sa.Unicode(500)), ("body", sa.Text(), sa.UnicodeText())):
            if not isinstance(have[name], (sa.Unicode, sa.UnicodeText)):
                op.alter_column("notifications", name, existing_type=old, type_=new, existing_nullable=False)
    for name, type_ in (("dedupe_key", sa.String(160)), ("hidden_at", sa.DateTime()),
                        ("broadcast_id", _key_type("notification_broadcasts"))):
        if name not in have:
            op.add_column("notifications", sa.Column(name, type_, nullable=True))
    # SQLite cannot add a FK to an existing table; the column itself is enough there
    if not _is_sqlite() and BROADCAST_FK not in {fk["name"] for fk in _insp().get_foreign_keys("notifications")}:
        op.create_foreign_key(BROADCAST_FK, "notifications", "notification_broadcasts", ["broadcast_id"], ["id"])
    idx = _indexes("notifications")
    if "ix_notifications_broadcast_id" not in idx:
        op.create_index("ix_notifications_broadcast_id", "notifications", ["broadcast_id"], unique=False)
    if "ux_notifications_user_dedupe" not in idx:
        op.create_index("ux_notifications_user_dedupe", "notifications", ["user_id", "dedupe_key"], unique=True,
                        sqlite_where=sa.text("dedupe_key IS NOT NULL"), mssql_where=sa.text("dedupe_key IS NOT NULL"))
    if "ix_notifications_inbox" not in idx:
        op.create_index("ix_notifications_inbox", "notifications", ["user_id", sa.text("created_at DESC")],
                        unique=False, mssql_include=["is_read", "hidden_at", "notification_type"])

    have = _columns("device_tokens")
    for name, type_ in TOKEN_COLUMNS:
        if name not in have:
            op.add_column("device_tokens", sa.Column(name, type_, nullable=True))

    if "notification_deliveries" not in _insp().get_table_names():
        op.create_table(
            "notification_deliveries",
            sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
            sa.Column("notification_id", _key_type("notifications"),
                      sa.ForeignKey("notifications.id", name="fk_notification_deliveries_notification_id_notifications"),
                      nullable=False),
            sa.Column("device_token_id", _key_type("device_tokens"),
                      sa.ForeignKey("device_tokens.id", name="fk_notification_deliveries_device_token_id_device_tokens"),
                      nullable=True),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default=sa.text("0")),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=True),
            sa.Column("claimed_at", sa.DateTime(), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("receipt_checked_at", sa.DateTime(), nullable=True),
            sa.Column("expo_ticket_id", sa.String(64), nullable=True),
            sa.Column("error_code", sa.String(50), nullable=True),
            sa.Column("error_message", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("notification_id", name="uq_notification_deliveries_notification_id"),
        )
    if "ix_notification_deliveries_due" not in _indexes("notification_deliveries"):
        op.create_index("ix_notification_deliveries_due", "notification_deliveries", ["status", "next_attempt_at"],
                        unique=False)


def downgrade() -> None:
    tables = [t for t in NEW_TABLES if t in _insp().get_table_names()]
    for table in tables:
        if op.get_bind().execute(sa.text(f"SELECT COUNT(*) FROM {table}")).scalar():
            raise RuntimeError(
                f"{table} contains records that a downgrade would delete. The previous backend version works on this "
                "schema, so going back to it needs no downgrade."
            )
    if "notification_deliveries" in tables:
        op.drop_table("notification_deliveries")
    idx = _indexes("notifications")
    for name in ("ix_notifications_inbox", "ux_notifications_user_dedupe", "ix_notifications_broadcast_id"):
        if name in idx:
            op.drop_index(name, table_name="notifications")
    if not _is_sqlite() and BROADCAST_FK in {fk["name"] for fk in _insp().get_foreign_keys("notifications")}:
        op.drop_constraint(BROADCAST_FK, "notifications", type_="foreignkey")
    for table, names in (("notifications", ("dedupe_key", "hidden_at", "broadcast_id")),
                         ("device_tokens", tuple(name for name, _type in TOKEN_COLUMNS))):
        have = _columns(table)
        for name in names:
            if name in have:
                op.drop_column(table, name)
    if "notification_broadcasts" in tables:
        op.drop_table("notification_broadcasts")
