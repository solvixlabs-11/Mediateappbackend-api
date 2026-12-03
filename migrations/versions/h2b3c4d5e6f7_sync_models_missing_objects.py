"""sync_models_missing_objects

Revision ID: h2b3c4d5e6f7
Revises: g1a2b3c4d5e6

Additive, idempotent migration that brings a database built from migrations up to the current
SQLAlchemy models: 7 tables that no earlier revision creates (including report_definitions), soft-delete
columns, `master_items.is_provisional`, and the missing indexes / foreign keys. Every step is skipped when the object already exists, so it is safe on
databases that were extended by hand (the previous `migrate_w*_schema.py` scripts) and on a fresh database.
It never drops, alters or renames anything.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "h2b3c4d5e6f7"
down_revision: str | Sequence[str] | None = "g1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _insp() -> sa.engine.reflection.Inspector:
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _insp().has_table(name)


def _has_column(table: str, column: str) -> bool:
    return _has_table(table) and column in {c["name"] for c in _insp().get_columns(table)}


def _has_index(table: str, name: str, columns: list[str]) -> bool:
    """True if an index with this name OR on exactly these columns already exists."""
    if not _has_table(table):
        return False
    for ix in _insp().get_indexes(table):
        if ix["name"] == name or list(ix["column_names"]) == columns:
            return True
    return False


def _has_fk(table: str, columns: list[str], referred: str) -> bool:
    return any(
        list(fk["constrained_columns"]) == columns and fk["referred_table"] == referred
        for fk in _insp().get_foreign_keys(table)
    )


def upgrade() -> None:
    # 1. Tables that no earlier revision creates
    if not _has_table("app_releases"):
        op.create_table('app_releases',
            sa.Column('version', sa.String(length=30), nullable=False),
            sa.Column('title', sa.String(length=200), nullable=False),
            sa.Column('release_date', sa.Date(), nullable=False),
            sa.Column('release_type', sa.String(length=30), nullable=False),
            sa.Column('summary', sa.String(length=500), nullable=False),
            sa.Column('highlights_json', sa.UnicodeText(), nullable=True),
            sa.Column('target_audience', sa.String(length=30), nullable=False),
            sa.Column('is_published', sa.Boolean(), nullable=False),
            sa.Column('apk_download_url', sa.String(length=500), nullable=True),
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
            sa.Column('client_uuid', sa.String(length=36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('updated_by', sa.BigInteger(), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False),
            sa.Column('is_deleted', sa.Boolean(), nullable=False),
            sa.Column('row_version', sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint('id')
            )
    if not _has_table("company_profile"):
        op.create_table('company_profile',
            sa.Column('company_name', sa.String(length=150), nullable=False),
            sa.Column('company_code', sa.String(length=50), nullable=False),
            sa.Column('area', sa.String(length=100), nullable=True),
            sa.Column('address', sa.Text(), nullable=True),
            sa.Column('city', sa.String(length=100), nullable=True),
            sa.Column('state', sa.String(length=100), nullable=True),
            sa.Column('pincode', sa.String(length=20), nullable=True),
            sa.Column('phone_no', sa.String(length=50), nullable=True),
            sa.Column('mobile_no', sa.String(length=50), nullable=True),
            sa.Column('email', sa.String(length=100), nullable=True),
            sa.Column('website', sa.String(length=100), nullable=True),
            sa.Column('logo_file_id', sa.BigInteger(), nullable=True),
            sa.Column('signature_file_id', sa.BigInteger(), nullable=True),
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
            sa.Column('client_uuid', sa.String(length=36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('updated_by', sa.BigInteger(), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False),
            sa.Column('is_deleted', sa.Boolean(), nullable=False),
            sa.Column('row_version', sa.Integer(), nullable=False),
            sa.PrimaryKeyConstraint('id')
            )
    if not _has_table("employee_profiles"):
        op.create_table('employee_profiles',
            sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
            sa.Column('user_id', sa.BigInteger(), nullable=False),
            sa.Column('reg_code', sa.String(length=50), nullable=True),
            sa.Column('dob', sa.String(length=20), nullable=True),
            sa.Column('doj', sa.String(length=20), nullable=True),
            sa.Column('delay_days', sa.Integer(), nullable=False),
            sa.Column('alt_phone', sa.String(length=20), nullable=True),
            sa.Column('aadhar_no', sa.String(length=50), nullable=True),
            sa.Column('pan_no', sa.String(length=50), nullable=True),
            sa.Column('driving_license', sa.String(length=50), nullable=True),
            sa.Column('uan_no', sa.String(length=50), nullable=True),
            sa.Column('esic_no', sa.String(length=50), nullable=True),
            sa.Column('contact_person_name', sa.String(length=100), nullable=True),
            sa.Column('address_line1', sa.String(length=255), nullable=True),
            sa.Column('address_line2', sa.String(length=255), nullable=True),
            sa.Column('address_line3', sa.String(length=255), nullable=True),
            sa.Column('area_name', sa.String(length=100), nullable=True),
            sa.Column('pincode', sa.String(length=20), nullable=True),
            sa.Column('city', sa.String(length=100), nullable=True),
            sa.Column('district', sa.String(length=100), nullable=True),
            sa.Column('state_code', sa.String(length=20), nullable=True),
            sa.Column('state', sa.String(length=100), nullable=True),
            sa.Column('latitude', sa.Float(), nullable=True),
            sa.Column('longitude', sa.Float(), nullable=True),
            sa.Column('bank_account_no', sa.String(length=50), nullable=True),
            sa.Column('bank_beneficiary_name', sa.String(length=100), nullable=True),
            sa.Column('bank_branch', sa.String(length=100), nullable=True),
            sa.Column('hq_allowance', sa.Float(), nullable=True),
            sa.Column('ex_allowance', sa.Float(), nullable=True),
            sa.Column('os_allowance', sa.Float(), nullable=True),
            sa.Column('salary', sa.Float(), nullable=True),
            sa.Column('mobile_exp', sa.Float(), nullable=True),
            sa.Column('internet_exp', sa.Float(), nullable=True),
            sa.Column('per_km_rate', sa.Float(), nullable=True),
            sa.Column('minimum_km', sa.Float(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id')
            )
    if not _has_table("meetings"):
        op.create_table('meetings',
            sa.Column('agenda', sa.String(length=255), nullable=False),
            sa.Column('meeting_type', sa.String(length=50), nullable=False),
            sa.Column('start_date', sa.DateTime(), nullable=False),
            sa.Column('end_date', sa.DateTime(), nullable=False),
            sa.Column('created_by_id', sa.BigInteger(), nullable=False),
            sa.Column('organiser_id', sa.BigInteger(), nullable=False),
            sa.Column('location', sa.String(length=255), nullable=True),
            sa.Column('status', sa.String(length=50), nullable=False),
            sa.Column('remarks', sa.Text(), nullable=True),
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
            sa.Column('client_uuid', sa.String(length=36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('updated_by', sa.BigInteger(), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False),
            sa.Column('is_deleted', sa.Boolean(), nullable=False),
            sa.Column('row_version', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], ),
            sa.ForeignKeyConstraint(['organiser_id'], ['users.id'], ),
            sa.PrimaryKeyConstraint('id')
            )
    if not _has_table("standard_route_charts"):
        op.create_table('standard_route_charts',
            sa.Column('emp_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
            sa.Column('territory_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
            sa.Column('name', sa.String(length=150), nullable=False),
            sa.Column('city', sa.String(length=100), nullable=True),
            sa.Column('allowance', sa.String(length=50), nullable=False),
            sa.Column('mode', sa.String(length=50), nullable=False),
            sa.Column('field_type', sa.String(length=50), nullable=False),
            sa.Column('status', sa.String(length=50), nullable=False),
            sa.Column('details', sa.Text(), nullable=True),
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
            sa.Column('client_uuid', sa.String(length=36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('updated_by', sa.BigInteger(), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False),
            sa.Column('is_deleted', sa.Boolean(), nullable=False),
            sa.Column('row_version', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['emp_id'], ['users.id'], ),
            sa.ForeignKeyConstraint(['territory_id'], ['territories.id'], ),
            sa.PrimaryKeyConstraint('id')
            )
    if not _has_table("tour_plan_locks"):
        op.create_table('tour_plan_locks',
            sa.Column('scope', sa.String(length=50), nullable=False),
            sa.Column('scope_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
            sa.Column('month', sa.Integer(), nullable=False),
            sa.Column('year', sa.Integer(), nullable=False),
            sa.Column('financial_year', sa.String(length=20), nullable=False),
            sa.Column('cutoff_date', sa.Date(), nullable=False),
            sa.Column('status', sa.String(length=50), nullable=False),
            sa.Column('reason', sa.Text(), nullable=True),
            sa.Column('created_by_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
            sa.Column('unlocked_by_id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=True),
            sa.Column('unlocked_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), autoincrement=True, nullable=False),
            sa.Column('client_uuid', sa.String(length=36), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('created_by', sa.BigInteger(), nullable=True),
            sa.Column('updated_by', sa.BigInteger(), nullable=True),
            sa.Column('is_active', sa.Boolean(), nullable=False),
            sa.Column('is_deleted', sa.Boolean(), nullable=False),
            sa.Column('row_version', sa.Integer(), nullable=False),
            sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], ),
            sa.ForeignKeyConstraint(['unlocked_by_id'], ['users.id'], ),
            sa.PrimaryKeyConstraint('id')
            )

    if not _has_table("report_definitions"):
        op.create_table('report_definitions',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=100), nullable=False),
        sa.Column('name', sa.String(length=150), nullable=False),
        sa.Column('group', sa.String(length=100), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=True),
        sa.Column('sort_order', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=50), nullable=False),
        sa.Column('unavailable_reason', sa.String(length=255), nullable=True),
        sa.Column('formats', sa.JSON(), nullable=False),
        sa.Column('filter_schema', sa.JSON(), nullable=False),
        sa.Column('allowed_roles', sa.JSON(), nullable=False),
        sa.Column('data_as_of_source', sa.String(length=100), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
        )

    # 2. Soft-delete columns and provisional master items
    if _has_table("dcr_visits") and not _has_column("dcr_visits", "deleted_at"):
        op.add_column('dcr_visits', sa.Column('deleted_at', sa.DateTime(), nullable=True))
    if _has_table("dcr_visits") and not _has_column("dcr_visits", "deleted_by_id"):
        op.add_column('dcr_visits', sa.Column('deleted_by_id', sa.Integer(), nullable=True))
    if _has_table("dcr_visits") and not _has_column("dcr_visits", "deletion_reason"):
        op.add_column('dcr_visits', sa.Column('deletion_reason', sa.Text(), nullable=True))
    if _has_table("dcr_visits") and not _has_column("dcr_visits", "deletion_token"):
        op.add_column('dcr_visits', sa.Column('deletion_token', sa.String(length=100), nullable=True))
    if _has_table("follow_ups") and not _has_column("follow_ups", "deleted_at"):
        op.add_column('follow_ups', sa.Column('deleted_at', sa.DateTime(), nullable=True))
    if _has_table("follow_ups") and not _has_column("follow_ups", "deleted_by_id"):
        op.add_column('follow_ups', sa.Column('deleted_by_id', sa.Integer(), nullable=True))
    if _has_table("follow_ups") and not _has_column("follow_ups", "deletion_reason"):
        op.add_column('follow_ups', sa.Column('deletion_reason', sa.Text(), nullable=True))
    if _has_table("follow_ups") and not _has_column("follow_ups", "deletion_token"):
        op.add_column('follow_ups', sa.Column('deletion_token', sa.String(length=100), nullable=True))
    if _has_table("master_items") and not _has_column("master_items", "is_provisional"):
        # server_default is required so existing rows can be added on SQL Server
        op.add_column(
            'master_items',
            sa.Column('is_provisional', sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if _has_table("planned_visits") and not _has_column("planned_visits", "deleted_at"):
        op.add_column('planned_visits', sa.Column('deleted_at', sa.DateTime(), nullable=True))
    if _has_table("planned_visits") and not _has_column("planned_visits", "deleted_by_id"):
        op.add_column('planned_visits', sa.Column('deleted_by_id', sa.Integer(), nullable=True))
    if _has_table("planned_visits") and not _has_column("planned_visits", "deletion_reason"):
        op.add_column('planned_visits', sa.Column('deletion_reason', sa.Text(), nullable=True))
    if _has_table("planned_visits") and not _has_column("planned_visits", "deletion_token"):
        op.add_column('planned_visits', sa.Column('deletion_token', sa.String(length=100), nullable=True))

    # 3. Indexes (skipped when an index with the same name or columns exists)
    if _has_table("app_releases") and not _has_index("app_releases", "ix_app_releases_client_uuid", ['client_uuid']):
        op.create_index(op.f('ix_app_releases_client_uuid'), 'app_releases', ['client_uuid'], unique=True)
    if _has_table("app_releases") and not _has_index("app_releases", "ix_app_releases_is_published", ['is_published']):
        op.create_index(op.f('ix_app_releases_is_published'), 'app_releases', ['is_published'], unique=False)
    if _has_table("app_releases") and not _has_index("app_releases", "ix_app_releases_release_date", ['release_date']):
        op.create_index(op.f('ix_app_releases_release_date'), 'app_releases', ['release_date'], unique=False)
    if _has_table("app_releases") and not _has_index("app_releases", "ix_app_releases_version", ['version']):
        op.create_index(op.f('ix_app_releases_version'), 'app_releases', ['version'], unique=False)
    if _has_table("company_profile") and not _has_index("company_profile", "ix_company_profile_client_uuid", ['client_uuid']):
        op.create_index(op.f('ix_company_profile_client_uuid'), 'company_profile', ['client_uuid'], unique=True)
    if _has_table("employee_profiles") and not _has_index("employee_profiles", "ix_employee_profiles_user_id", ['user_id']):
        op.create_index(op.f('ix_employee_profiles_user_id'), 'employee_profiles', ['user_id'], unique=True)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_agenda", ['agenda']):
        op.create_index(op.f('ix_meetings_agenda'), 'meetings', ['agenda'], unique=False)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_client_uuid", ['client_uuid']):
        op.create_index(op.f('ix_meetings_client_uuid'), 'meetings', ['client_uuid'], unique=True)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_created_by_id", ['created_by_id']):
        op.create_index(op.f('ix_meetings_created_by_id'), 'meetings', ['created_by_id'], unique=False)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_meeting_type", ['meeting_type']):
        op.create_index(op.f('ix_meetings_meeting_type'), 'meetings', ['meeting_type'], unique=False)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_organiser_id", ['organiser_id']):
        op.create_index(op.f('ix_meetings_organiser_id'), 'meetings', ['organiser_id'], unique=False)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_start_date", ['start_date']):
        op.create_index(op.f('ix_meetings_start_date'), 'meetings', ['start_date'], unique=False)
    if _has_table("meetings") and not _has_index("meetings", "ix_meetings_status", ['status']):
        op.create_index(op.f('ix_meetings_status'), 'meetings', ['status'], unique=False)
    if _has_table("standard_route_charts") and not _has_index("standard_route_charts", "ix_standard_route_charts_client_uuid", ['client_uuid']):
        op.create_index(op.f('ix_standard_route_charts_client_uuid'), 'standard_route_charts', ['client_uuid'], unique=True)
    if _has_table("standard_route_charts") and not _has_index("standard_route_charts", "ix_standard_route_charts_status", ['status']):
        op.create_index(op.f('ix_standard_route_charts_status'), 'standard_route_charts', ['status'], unique=False)
    if _has_table("tour_plan_locks") and not _has_index("tour_plan_locks", "ix_tour_plan_locks_client_uuid", ['client_uuid']):
        op.create_index(op.f('ix_tour_plan_locks_client_uuid'), 'tour_plan_locks', ['client_uuid'], unique=True)
    if _has_table("tour_plan_locks") and not _has_index("tour_plan_locks", "ix_tour_plan_locks_status", ['status']):
        op.create_index(op.f('ix_tour_plan_locks_status'), 'tour_plan_locks', ['status'], unique=False)
    if _has_table("audit_logs") and not _has_index("audit_logs", "ix_audit_logs_channel", ['channel']):
        op.create_index(op.f('ix_audit_logs_channel'), 'audit_logs', ['channel'], unique=False)
    if _has_table("audit_logs") and not _has_index("audit_logs", "ix_audit_logs_request_id", ['request_id']):
        op.create_index(op.f('ix_audit_logs_request_id'), 'audit_logs', ['request_id'], unique=False)
    if _has_table("audit_logs") and not _has_index("audit_logs", "ix_audit_logs_result", ['result']):
        op.create_index(op.f('ix_audit_logs_result'), 'audit_logs', ['result'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_chemist_id", ['chemist_id']):
        op.create_index(op.f('ix_dcr_visits_chemist_id'), 'dcr_visits', ['chemist_id'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_deleted_at", ['deleted_at']):
        op.create_index(op.f('ix_dcr_visits_deleted_at'), 'dcr_visits', ['deleted_at'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_deletion_token", ['deletion_token']):
        op.create_index(op.f('ix_dcr_visits_deletion_token'), 'dcr_visits', ['deletion_token'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_doctor_id", ['doctor_id']):
        op.create_index(op.f('ix_dcr_visits_doctor_id'), 'dcr_visits', ['doctor_id'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_hospital_id", ['hospital_id']):
        op.create_index(op.f('ix_dcr_visits_hospital_id'), 'dcr_visits', ['hospital_id'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_planned_visit_id", ['planned_visit_id']):
        op.create_index(op.f('ix_dcr_visits_planned_visit_id'), 'dcr_visits', ['planned_visit_id'], unique=False)
    if _has_table("dcr_visits") and not _has_index("dcr_visits", "ix_dcr_visits_stockist_id", ['stockist_id']):
        op.create_index(op.f('ix_dcr_visits_stockist_id'), 'dcr_visits', ['stockist_id'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_chemist_id", ['chemist_id']):
        op.create_index(op.f('ix_follow_ups_chemist_id'), 'follow_ups', ['chemist_id'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_deleted_at", ['deleted_at']):
        op.create_index(op.f('ix_follow_ups_deleted_at'), 'follow_ups', ['deleted_at'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_deletion_token", ['deletion_token']):
        op.create_index(op.f('ix_follow_ups_deletion_token'), 'follow_ups', ['deletion_token'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_doctor_id", ['doctor_id']):
        op.create_index(op.f('ix_follow_ups_doctor_id'), 'follow_ups', ['doctor_id'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_hospital_id", ['hospital_id']):
        op.create_index(op.f('ix_follow_ups_hospital_id'), 'follow_ups', ['hospital_id'], unique=False)
    if _has_table("follow_ups") and not _has_index("follow_ups", "ix_follow_ups_stockist_id", ['stockist_id']):
        op.create_index(op.f('ix_follow_ups_stockist_id'), 'follow_ups', ['stockist_id'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_chemist_id", ['chemist_id']):
        op.create_index(op.f('ix_planned_visits_chemist_id'), 'planned_visits', ['chemist_id'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_deleted_at", ['deleted_at']):
        op.create_index(op.f('ix_planned_visits_deleted_at'), 'planned_visits', ['deleted_at'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_deletion_token", ['deletion_token']):
        op.create_index(op.f('ix_planned_visits_deletion_token'), 'planned_visits', ['deletion_token'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_doctor_id", ['doctor_id']):
        op.create_index(op.f('ix_planned_visits_doctor_id'), 'planned_visits', ['doctor_id'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_hospital_id", ['hospital_id']):
        op.create_index(op.f('ix_planned_visits_hospital_id'), 'planned_visits', ['hospital_id'], unique=False)
    if _has_table("planned_visits") and not _has_index("planned_visits", "ix_planned_visits_stockist_id", ['stockist_id']):
        op.create_index(op.f('ix_planned_visits_stockist_id'), 'planned_visits', ['stockist_id'], unique=False)

    for _t, _c, _u in (
        ("report_definitions", "group", False),
        ("report_definitions", "id", False),
        ("report_definitions", "key", True),
        ("report_definitions", "name", False),
        ("report_definitions", "status", False),
        ("mapping_batch_items", "employee_id", False),
        ("mapping_batches", "target_employee_id", False),
        ("app_settings", "client_uuid", True),
        ("geofence_settings", "client_uuid", True),
        ("mapping_batch_items", "client_uuid", True),
        ("mapping_batches", "client_uuid", True),
        ("setting_history", "client_uuid", True),
    ):
        _name = f"ix_{_t}_{_c}"
        if _has_table(_t) and not _has_index(_t, _name, [_c]):
            op.create_index(_name, _t, [_c], unique=_u)

    # 4. Foreign keys for the soft-delete user reference (named so they can also run on SQLite)
    if _has_column("dcr_visits", "deleted_by_id") and not _has_fk("dcr_visits", ['deleted_by_id'], "users"):
        with op.batch_alter_table("dcr_visits") as batch_op:
            batch_op.create_foreign_key("fk_dcr_visits_deleted_by_id_users", "users", ['deleted_by_id'], ['id'], ondelete="SET NULL")
    if _has_column("follow_ups", "deleted_by_id") and not _has_fk("follow_ups", ['deleted_by_id'], "users"):
        with op.batch_alter_table("follow_ups") as batch_op:
            batch_op.create_foreign_key("fk_follow_ups_deleted_by_id_users", "users", ['deleted_by_id'], ['id'], ondelete="SET NULL")
    if _has_column("planned_visits", "deleted_by_id") and not _has_fk("planned_visits", ['deleted_by_id'], "users"):
        with op.batch_alter_table("planned_visits") as batch_op:
            batch_op.create_foreign_key("fk_planned_visits_deleted_by_id_users", "users", ['deleted_by_id'], ['id'], ondelete="SET NULL")


def downgrade() -> None:
    """Forward-only: these objects may pre-exist in real databases, so nothing is dropped here."""
    raise NotImplementedError("Forward-only additive migration; restore from backup if needed.")
