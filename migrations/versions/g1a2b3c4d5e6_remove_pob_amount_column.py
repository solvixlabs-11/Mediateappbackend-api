"""remove_pob_amount_column

Revision ID: g1a2b3c4d5e6
Revises: f9a0b1c2d3e4
Create Date: 2026-12-03 01:35:00.000000

Removes the obsolete `pob_amount` column from `dcr_visits` along with its
SQL Server default constraint (if present). Not auto-executed on production
databases without explicit approval.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "g1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "f9a0b1c2d3e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop obsolete `pob_amount` column from `dcr_visits` safely."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("dcr_visits")}
    if "pob_amount" not in cols:
        return

    if bind.dialect.name == "mssql":
        # SQL Server requires dropping the column's default constraint before DROP COLUMN.
        op.execute(
            """
            DECLARE @dfName NVARCHAR(256);
            SELECT @dfName = dc.name
            FROM sys.default_constraints dc
            INNER JOIN sys.columns c
                ON dc.parent_object_id = c.object_id AND dc.parent_column_id = c.column_id
            WHERE dc.parent_object_id = OBJECT_ID('dcr_visits')
              AND c.name = 'pob_amount';
            IF @dfName IS NOT NULL
                EXEC('ALTER TABLE dcr_visits DROP CONSTRAINT [' + @dfName + ']');
            """
        )

    op.drop_column("dcr_visits", "pob_amount")


def downgrade() -> None:
    """Restore `pob_amount` column on `dcr_visits` if rollback is required."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    cols = {c["name"] for c in inspector.get_columns("dcr_visits")}
    if "pob_amount" not in cols:
        op.add_column(
            "dcr_visits",
            sa.Column("pob_amount", sa.Numeric(12, 2), nullable=False, server_default="0.00"),
        )
