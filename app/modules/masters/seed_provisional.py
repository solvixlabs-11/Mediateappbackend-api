"""Seed provisional values for the unverified masters (Wave W6).

1. ATTACHMENT_TYPE: Customer KYC & verification document types
2. DOCTOR_TYPE: Doctor operational classification (Consultant, RMO, GP, Super Specialist)
3. SUPPLIER: Distributors / Vendors supplying promotional items
"""

import logging

from sqlalchemy.orm import Session

from app.modules.masters.models import MasterItem

logger = logging.getLogger(__name__)

PROVISIONAL_MASTERS = [
    # 1. ATTACHMENT_TYPE
    ("ATTACHMENT_TYPE", "KYC_PAN", "PAN Card Verification", "Customer PAN card copy for verification & compliance", 1),
    ("ATTACHMENT_TYPE", "KYC_AADHAAR", "Aadhaar Card Copy", "Identity verification document", 2),
    ("ATTACHMENT_TYPE", "DRUG_LICENSE", "Drug License Copy", "Form 20B/21B retail/wholesale drug license copy", 3),
    ("ATTACHMENT_TYPE", "GST_CERT", "GST Certificate", "GST registration certificate", 4),
    ("ATTACHMENT_TYPE", "CLINIC_PHOTO", "Clinic / Shop Front Photo", "Geo-tagged photo of customer premises", 5),

    # 2. DOCTOR_TYPE
    ("DOCTOR_TYPE", "CONSULTANT", "Consultant Doctor", "Senior hospital/private consultant", 1),
    ("DOCTOR_TYPE", "RMO", "Resident Medical Officer", "Hospital residential staff doctor", 2),
    ("DOCTOR_TYPE", "GP", "General Practitioner", "Neighborhood primary care physician", 3),
    ("DOCTOR_TYPE", "SUPER_SPEC", "Super Specialist", "DM / MCh specialized doctor", 4),

    # 3. SUPPLIER
    ("SUPPLIER", "SUP_CIPLA", "Cipla Distribution Hub", "Bulk finished goods supplier", 1),
    ("SUPPLIER", "SUP_SUN", "Sun Pharma C&F", "Regional consignment & forwarding agent", 2),
    ("SUPPLIER", "SUP_TORRENT", "Torrent Logistics", "Primary distributor", 3),
]


def seed_provisional_masters(db: Session) -> None:
    """Seed provisional items with is_provisional=True."""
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
