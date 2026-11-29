"""Seeder for General Settings."""

from sqlalchemy.orm import Session
from app.modules.masters.models import MasterItem
from seed.base import SeedResult, load_json


OBSOLETE_MASTER_TYPES = (
    "ENTRY_CONFIG",
    "APPLICATION_SETTING",
    "HOSPITAL_CATEGORY",
    "ISSUE_TYPE",
    "PRODUCT_GALLERY",
    "UNIT",
)
OBSOLETE_GENERAL_SETTING_CODES = (
    "chemist_sales.nrv_formula",
    "reimbursement.cutoff_day_next_month",
    "sample_issue.show_total_value",
    "reimbursement.allow_edit_distance",
    "reimbursement.allow_edit_allowance",
)


def run(session: Session, dev: bool = False) -> SeedResult:
    result = SeedResult(name="general_settings")
    session.query(MasterItem).filter(MasterItem.type.in_(OBSOLETE_MASTER_TYPES)).delete(
        synchronize_session=False
    )
    session.query(MasterItem).filter(
        MasterItem.type == "GENERAL_SETTING",
        MasterItem.code.in_(OBSOLETE_GENERAL_SETTING_CODES),
    ).delete(synchronize_session=False)
    data = load_json("general_settings.json")
    for row in data:
        code = row["key"]
        existing = (
            session.query(MasterItem)
            .filter(MasterItem.type == "GENERAL_SETTING", MasterItem.code == code)
            .first()
        )
        # Store as: name = module, description = question | answer
        name = row["module"]
        desc = f"{row['question']} -> {row['value']} ({row['value_type']})"
        if existing:
            changed = False
            if existing.name != name:
                existing.name = name
                changed = True
            if existing.description != desc:
                existing.description = desc
                changed = True
            if existing.sort_order != row.get("sort_order", 0):
                existing.sort_order = row.get("sort_order", 0)
                changed = True
            if existing.is_deleted:
                existing.is_deleted = False
                existing.is_active = True
                changed = True
            if changed:
                result.updated += 1
            else:
                result.unchanged += 1
        else:
            item = MasterItem(
                type="GENERAL_SETTING",
                code=code,
                name=name,
                description=desc,
                sort_order=row.get("sort_order", 0),
                is_active=True,
            )
            session.add(item)
            result.created += 1
    session.flush()
    return result
