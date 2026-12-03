"""cleanup_removed_features

Revision ID: c4d5e6f7a8b9
Revises: b2c3d4e5f6a7
Create Date: 2026-11-29 15:45:00.000000

Forward-only migration removing database records and exclusive tables
belonging to permanently removed Mediate MR features while preserving shared
general expenses, financial_year filter options, and core business data.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d5e6f7a8b9"
down_revision: str | Sequence[str] | None = "b2c3d4e5f6a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(name: str) -> bool:
    """True when the table exists; lets this cleanup run on a database built from scratch."""
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    """Remove obsolete rows and exclusive tables for permanently removed modules."""
    # 1. Remove obsolete report definitions (table is not created by any migration: only some
    #    databases have it, so every DELETE below is skipped when its table is absent)
    if _has_table("report_definitions"):
        _delete_obsolete_report_definitions()
    if _has_table("app_settings"):
        op.execute("DELETE FROM app_settings WHERE [key] = 'expense.limit_enforcement'")
    if _has_table("master_items"):
        _delete_obsolete_master_items()
    if _has_table("role_permissions") and _has_table("permissions"):
        _delete_obsolete_permissions()
    _drop_exclusive_tables()


def _delete_obsolete_report_definitions() -> None:
    op.execute(
        """
        DELETE FROM report_definitions
        WHERE [key] IN (
            'expense_statement',
            'order_register',
            'sample_balance',
            'product_comparison',
            'chemist_wise_sales',
            'stockist_wise_sales',
            'primary_sales',
            'monthly_business',
            'target_vs_achievement',
            'collection_report',
            'credit_note_report',
            'outstanding_report',
            'pp_and_ivset',
            'steriport_and_ffs'
        )
        """
    )



def _delete_obsolete_master_items() -> None:
    # Preserves FINANCIAL_YEAR and EXPENSE_TYPE
    op.execute(
        """
        DELETE FROM master_items
        WHERE type IN (
            'ENTRY_CONFIG',
            'APPLICATION_SETTING',
            'HOSPITAL_CATEGORY',
            'ISSUE_TYPE',
            'PRODUCT_GALLERY',
            'UNIT'
        )
        OR (
            type = 'GENERAL_SETTING'
            AND code IN (
                'chemist_sales.nrv_formula',
                'reimbursement.cutoff_day_next_month',
                'sample_issue.show_total_value',
                'reimbursement.allow_edit_distance',
                'reimbursement.allow_edit_allowance'
            )
        )
        """
    )



def _delete_obsolete_permissions() -> None:
    # role_permissions (children) first, then permissions (parents)
    op.execute(
        """
        DELETE FROM role_permissions
        WHERE permission_id IN (
            SELECT id FROM permissions
            WHERE code IN ('expense_limits:read', 'expense_limits:write', 'orders:read', 'orders:write')
        )
        """
    )
    op.execute(
        """
        DELETE FROM permissions
        WHERE code IN ('expense_limits:read', 'expense_limits:write', 'orders:read', 'orders:write')
        """
    )



def _drop_exclusive_tables() -> None:
    # FK-safe child -> parent order
    for table_name in (
        "expense_payouts",
        "expense_limits",
        "financial_years",
        "mobile_registrations",
        "order_items",
        "orders",
        "product_visual_aids",
        "sample_allocations",
        "sample_inwards",
        "sample_issues",
        "sample_ledgers",
        "sample_stocks",
        "products",
        "targets",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table_name}")


def downgrade() -> None:
    """Forward-only cleanup migration; restore from pre-cleanup backup if needed."""
    raise NotImplementedError("Forward-only cleanup migration; restore from backup.")
