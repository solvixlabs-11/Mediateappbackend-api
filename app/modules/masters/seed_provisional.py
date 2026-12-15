"""Seed provisional values for the unverified masters (Wave W6).

DOCTOR_TYPE: Doctor operational classification (Consultant, RMO, GP, Super Specialist)
"""

import logging

from sqlalchemy.orm import Session

from app.modules.masters.models import MasterItem

logger = logging.getLogger(__name__)

PROVISIONAL_MASTERS = [
    # DOCTOR_TYPE
    ("DOCTOR_TYPE", "CONSULTANT", "Consultant Doctor", "Senior hospital/private consultant", 1),
    ("DOCTOR_TYPE", "RMO", "Resident Medical Officer", "Hospital residential staff doctor", 2),
    ("DOCTOR_TYPE", "GP", "General Practitioner", "Neighborhood primary care physician", 3),
    ("DOCTOR_TYPE", "SUPER_SPEC", "Super Specialist", "DM / MCh specialized doctor", 4),
]


def seed_provisional_masters(db: Session) -> None:
    """Seed provisional items with is_provisional=True."""
    db.flush()  # rows added earlier in this session must be visible to the lookups below
    for item_type, code, name, desc, order in PROVISIONAL_MASTERS:
        existing = (
            db.query(MasterItem)
            .filter(MasterItem.type == item_type, MasterItem.code == code)
            .first()
        )
        if not existing:
            item = MasterItem(
                type=item_type,
                code=code,
                name=name,
                description=desc,
                sort_order=order,
                is_provisional=True,
            )
            db.add(item)
            db.flush()
        else:
            existing.is_provisional = True
            db.flush()
    db.commit()
    logger.info("Provisional masters seeded successfully.")
