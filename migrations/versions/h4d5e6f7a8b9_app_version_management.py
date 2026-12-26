"""app_version_management

Revision ID: h4d5e6f7a8b9
Revises: g3c4d5e6f7a8
Create Date: 2026-12-26 18:00:00.000000

Applied to the development database on 2026-12-27, after a test on a full SQL Server 2025 copy. NOT applied to
production: that needs the owner's approval and a verified backup.
The backend that ships with this migration needs it: without ``device_registrations.app_version_code`` every mobile
sign-in fails. Apply the migration first, then start the new backend.

Additive only. No existing row is read, changed or deleted: old What's New notes keep NULL in the new columns.

1. ``app_releases``: NULLABLE columns platform, version_code, build_id, status, update_type, published_at,
   published_by; unique index ux_app_releases_platform_version_code, only where version_code is set, so old rows
   can never violate it. (SQL Server: hand-written changes to this table need QUOTED_IDENTIFIER ON, which sqlcmd
   leaves OFF unless started with -I.)
2. New table ``app_version_policies`` (one row per platform, created by the API on first use).
3. ``device_registrations``: NULLABLE column app_version_code.

Every step checks first, so a partly applied run can be repeated. On SQL Server the whole migration is one
transaction. With ``--sql`` (no connection) the checks are skipped and the full script is printed for review.

Going back: the previous backend version works on this schema, so returning to it needs no downgrade. The downgrade
exists for test databases and refuses to run once releases or policies exist, because it would destroy history.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

revision: str = "h4d5e6f7a8b9"
down_revision: str | Sequence[str] | None = "g3c4d5e6f7a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CODE_INDEX = "ux_app_releases_platform_version_code"
RELEASE_COLUMNS = (
    ("platform", sa.String(20)),
    ("version_code", sa.Integer()),
    ("build_id", sa.String(64)),
    ("status", sa.String(20)),
    ("update_type", sa.String(20)),
    ("published_at", sa.DateTime(timezone=True)),
    ("published_by", sa.BigInteger()),
)
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def _insp():
    return sa.inspect(op.get_bind())


def _has_table(table: str) -> bool:
    return not context.is_offline_mode() and table in _insp().get_table_names()


def _has_column(table: str, column: str) -> bool:
    return not context.is_offline_mode() and column in {c["name"] for c in _insp().get_columns(table)}


def _has_index(table: str, index: str) -> bool:
    return not context.is_offline_mode() and index in {i["name"] for i in _insp().get_indexes(table)}


def _release_key() -> sa.types.TypeEngine:
    """Type of app_releases.id: SQL Server refuses a foreign key between INT and BIGINT."""
    if context.is_offline_mode():
        return sa.BigInteger()
    id_type = next(c["type"] for c in _insp().get_columns("app_releases") if c["name"] == "id")
    return sa.BigInteger() if isinstance(id_type, sa.BigInteger) else sa.Integer()


def upgrade() -> None:
    for name, type_ in RELEASE_COLUMNS:
        if not _has_column("app_releases", name):
            op.add_column("app_releases", sa.Column(name, type_, nullable=True))
    if not _has_index("app_releases", CODE_INDEX):
        op.create_index(
            CODE_INDEX, "app_releases", ["platform", "version_code"], unique=True,
            mssql_where=sa.text("version_code IS NOT NULL"), sqlite_where=sa.text("version_code IS NOT NULL"),
        )

    if not _has_table("app_version_policies"):
        op.create_table(
            "app_version_policies",
            sa.Column("id", _ID, autoincrement=True, nullable=False),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("latest_release_id", _release_key(), nullable=True),
            sa.Column("minimum_version_code", sa.Integer(), nullable=True),
            sa.Column("notify_enabled", sa.Boolean(), nullable=False),
            sa.Column("client_uuid", sa.String(36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", sa.BigInteger(), nullable=True),
            sa.Column("updated_by", sa.BigInteger(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("is_deleted", sa.Boolean(), nullable=False),
            sa.Column("row_version", sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint("id", name="pk_app_version_policies"),
            sa.UniqueConstraint("platform", name="uq_app_version_policies_platform"),
            sa.ForeignKeyConstraint(
                ["latest_release_id"], ["app_releases.id"], name="fk_app_version_policies_latest_release_id"
            ),
        )
    if not _has_index("app_version_policies", "ix_app_version_policies_client_uuid"):
        op.create_index("ix_app_version_policies_client_uuid", "app_version_policies", ["client_uuid"], unique=True)

    if not _has_column("device_registrations", "app_version_code"):
        op.add_column("device_registrations", sa.Column("app_version_code", sa.Integer(), nullable=True))


def downgrade() -> None:
    if not context.is_offline_mode():
        for what, sql in (
            ("managed releases", "SELECT COUNT(*) FROM app_releases WHERE platform IS NOT NULL"),
            ("version policies", "SELECT COUNT(*) FROM app_version_policies"),
        ):
            if op.get_bind().execute(sa.text(sql)).scalar():
                raise RuntimeError(
                    f"The database contains {what} that a downgrade would destroy. The previous backend version "
                    "works on this schema, so going back to it needs no downgrade."
                )
    op.drop_column("device_registrations", "app_version_code")
    op.drop_table("app_version_policies")
    op.drop_index(CODE_INDEX, table_name="app_releases")
    for name, _type in reversed(RELEASE_COLUMNS):
        op.drop_column("app_releases", name)
