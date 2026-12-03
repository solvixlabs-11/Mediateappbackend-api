"""security_hardening

Revision ID: d7e8f9a0b1c2
Revises: c4d5e6f7a8b9
Create Date: 2026-11-30 18:00:00.000000

Additive-only migration for the enterprise security programme:

* ``refresh_tokens``: session metadata columns (device, ip, user agent, last use) - all nullable.
* ``device_registrations``: devices a user has signed in from, with last reported posture.
* ``security_events``: append-only, hash-chained security event log.
* ``gps_evidence``: every GPS reading evaluated for attendance/visits with the server decision.

No existing column or table is altered or dropped, so the migration can be rolled back by dropping what it adds.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d7e8f9a0b1c2"
down_revision: str | Sequence[str] | None = "c4d5e6f7a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ID = sa.BigInteger().with_variant(sa.Integer, "sqlite")


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return column in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    """Idempotent: safe to re-run if the DDL was already applied manually."""
    # 1. Session metadata on refresh tokens (one refresh-token family == one login session)
    if not _has_column("refresh_tokens", "device_id"):
        op.add_column("refresh_tokens", sa.Column("device_id", sa.String(64), nullable=True))
    if not _has_column("refresh_tokens", "ip_address"):
        op.add_column("refresh_tokens", sa.Column("ip_address", sa.String(45), nullable=True))
    if not _has_column("refresh_tokens", "user_agent"):
        op.add_column("refresh_tokens", sa.Column("user_agent", sa.String(255), nullable=True))
    if not _has_column("refresh_tokens", "last_used_at"):
        op.add_column("refresh_tokens", sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    if not any(i["name"] == "ix_refresh_tokens_device_id" for i in sa.inspect(op.get_bind()).get_indexes("refresh_tokens")):
        op.create_index("ix_refresh_tokens_device_id", "refresh_tokens", ["device_id"])

    # 2. Registered devices
    if not _has_table("device_registrations"):
        op.create_table(
            "device_registrations",
            sa.Column("id", _ID, primary_key=True, autoincrement=True),
            sa.Column("client_uuid", sa.String(36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", sa.BigInteger, nullable=True),
            sa.Column("updated_by", sa.BigInteger, nullable=True),
            sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("is_deleted", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("row_version", sa.Integer, nullable=False, server_default="1"),
            sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("device_id", sa.String(64), nullable=False),
            sa.Column("platform", sa.String(20), nullable=True),
            sa.Column("model", sa.String(100), nullable=True),
            sa.Column("os_version", sa.String(40), nullable=True),
            sa.Column("app_version", sa.String(40), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
            sa.Column("blocked_reason", sa.String(255), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_ip", sa.String(45), nullable=True),
            sa.Column("developer_options", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("is_rooted", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("is_emulator", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("debugger_attached", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("mock_location_enabled", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("integrity_verdict", sa.String(40), nullable=True),
            sa.Column("security_reported_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("user_id", "device_id", name="uq_device_user_device"),
        )
        op.create_index("ix_device_registrations_client_uuid", "device_registrations", ["client_uuid"], unique=True)
        op.create_index("ix_device_registrations_user_id", "device_registrations", ["user_id"])
        op.create_index("ix_device_registrations_device_id", "device_registrations", ["device_id"])
        op.create_index("ix_device_registrations_status", "device_registrations", ["status"])

    # 3. Tamper-evident security events
    if not _has_table("security_events"):
        op.create_table(
            "security_events",
            sa.Column("id", _ID, primary_key=True, autoincrement=True),
            sa.Column("event_id", sa.String(36), nullable=False),
            sa.Column("event_type", sa.String(60), nullable=False),
            sa.Column("risk_level", sa.String(10), nullable=False),
            sa.Column("user_id", sa.BigInteger, nullable=True),
            sa.Column("device_id", sa.String(64), nullable=True),
            sa.Column("ip_address", sa.String(45), nullable=True),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("description", sa.String(500), nullable=False),
            sa.Column("metadata_json", sa.Text, nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("prev_hash", sa.String(64), nullable=True),
            sa.Column("event_hash", sa.String(64), nullable=False),
        )
        op.create_index("ix_security_events_event_id", "security_events", ["event_id"], unique=True)
        op.create_index("ix_security_events_event_type", "security_events", ["event_type"])
        op.create_index("ix_security_events_risk_level", "security_events", ["risk_level"])
        op.create_index("ix_security_events_user_id", "security_events", ["user_id"])
        op.create_index("ix_security_events_device_id", "security_events", ["device_id"])
        op.create_index("ix_security_events_created_at", "security_events", ["created_at"])
        op.create_index("ix_security_events_type_time", "security_events", ["event_type", "created_at"])
        op.create_index("ix_security_events_user_time", "security_events", ["user_id", "created_at"])

    # 4. GPS evidence
    if not _has_table("gps_evidence"):
        op.create_table(
            "gps_evidence",
            sa.Column("id", _ID, primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.BigInteger, nullable=False),
            sa.Column("device_id", sa.String(64), nullable=True),
            sa.Column("kind", sa.String(20), nullable=False),
            sa.Column("entity_type", sa.String(30), nullable=True),
            sa.Column("entity_id", sa.BigInteger, nullable=True),
            sa.Column("latitude", sa.Float, nullable=True),
            sa.Column("longitude", sa.Float, nullable=True),
            sa.Column("accuracy_m", sa.Float, nullable=True),
            sa.Column("client_timestamp", sa.DateTime(timezone=True), nullable=True),
            sa.Column("server_timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("mock_flag", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("provider", sa.String(30), nullable=True),
            sa.Column("speed_kmh", sa.Float, nullable=True),
            sa.Column("distance_km", sa.Float, nullable=True),
            sa.Column("decision", sa.String(10), nullable=False),
            sa.Column("risk_level", sa.String(10), nullable=False),
            sa.Column("reasons", sa.String(500), nullable=True),
            sa.Column("ip_address", sa.String(45), nullable=True),
            sa.Column("request_id", sa.String(64), nullable=True),
        )
        op.create_index("ix_gps_evidence_user_id", "gps_evidence", ["user_id"])
        op.create_index("ix_gps_evidence_device_id", "gps_evidence", ["device_id"])
        op.create_index("ix_gps_evidence_server_timestamp", "gps_evidence", ["server_timestamp"])
        op.create_index("ix_gps_evidence_decision", "gps_evidence", ["decision"])
        op.create_index("ix_gps_evidence_user_time", "gps_evidence", ["user_id", "server_timestamp"])


def downgrade() -> None:
    """Drop only what this revision added (the security event log is lost on downgrade)."""
    op.drop_table("gps_evidence")
    op.drop_table("security_events")
    op.drop_table("device_registrations")
    op.drop_index("ix_refresh_tokens_device_id", table_name="refresh_tokens")
    for column in ("last_used_at", "user_agent", "ip_address", "device_id"):
        op.drop_column("refresh_tokens", column)
