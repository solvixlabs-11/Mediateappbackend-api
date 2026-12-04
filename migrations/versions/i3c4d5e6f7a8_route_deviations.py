"""route_deviations

Revision ID: i3c4d5e6f7a8
Revises: h2b3c4d5e6f7

Additive: creates the `route_deviations` table (MR route/city/area deviation requests). Skipped if it exists.
NOT yet applied to any database; apply only with the owner's approval.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "i3c4d5e6f7a8"
down_revision: str | Sequence[str] | None = "h2b3c4d5e6f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("route_deviations"):
        return
    op.create_table(
        "route_deviations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("client_uuid", sa.String(36), nullable=True, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False),
        sa.Column("row_version", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("deviation_date", sa.Date(), nullable=False),
        sa.Column("territory_id", sa.BigInteger(), sa.ForeignKey("territories.id"), nullable=True),
        sa.Column("city_id", sa.BigInteger(), sa.ForeignKey("cities.id"), nullable=True),
        sa.Column("area_id", sa.BigInteger(), sa.ForeignKey("areas.id"), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("status", sa.String(50), nullable=False),
        sa.Column("decided_by_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_remarks", sa.Text(), nullable=True),
    )
    op.create_index("ix_route_deviations_user_id", "route_deviations", ["user_id"])
    op.create_index("ix_route_deviations_deviation_date", "route_deviations", ["deviation_date"])
    op.create_index("ix_route_deviations_status", "route_deviations", ["status"])


def downgrade() -> None:
    op.drop_table("route_deviations")
