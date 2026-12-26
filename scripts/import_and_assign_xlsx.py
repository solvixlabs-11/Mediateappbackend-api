"""Import doctors & chemists from `scripts/employees_doctors_chemists.json` and assign them to employees.

DRY-RUN BY DEFAULT (never writes to DB unless `--apply` is passed).
Has zero dependency on external Excel files.

Usage:
    python scripts/import_and_assign_xlsx.py
    python scripts/import_and_assign_xlsx.py --apply
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.security import hash_password  # noqa: E402
from app.db.mixins import utc_now  # noqa: E402
from app.db.session import SessionLocal  # noqa: E402
from app.modules.customers.models import Chemist, CustomerAssignment, Doctor  # noqa: E402
from app.modules.masters.models import Area  # noqa: E402
from app.modules.territories.models import Territory  # noqa: E402
from app.modules.users.models import EmployeeProfile, Role, User  # noqa: E402

VALID_CATEGORIES: set[str] = {"A+", "A", "B", "C"}
DEFAULT_JSON = Path(__file__).resolve().parent / "employees_doctors_chemists.json"


def _parse_iso_date(val: str | None) -> date | None:
    return date.fromisoformat(val) if val else None


def _ensure_employee(db, batch: dict, admin_id: int) -> tuple[User, bool]:
    reg_code = batch.get("registration_code")
    email = batch.get("email")

    # Look up by registration_code (excluding placeholder Test users) or email or full_name
    user = None
    if email:
        candidate = db.query(User).filter(User.email == email, User.is_deleted == False).first()  # noqa: E712
        if candidate and candidate.full_name.upper() == batch["emp_name"].upper():
            user = candidate
        elif candidate and candidate.full_name.startswith("Test "):
            # Release placeholder test user so the real employee can use this reg_code/email
            candidate.is_active = False
            candidate.is_deleted = True
            candidate.registration_code = None
            candidate.email = f"deactivated_{candidate.id}_{candidate.email}"
            db.flush()

    if not user:
        user = db.query(User).filter(User.full_name == batch["emp_name"], User.is_deleted == False).first()  # noqa: E712

    if user:
        return user, False

    role_code = batch.get("role_code", "MANAGER")
    role = db.query(Role).filter(Role.code == role_code).first()
    if not role:
        raise RuntimeError(f"Role {role_code!r} not found")

    temp_pw = secrets.token_urlsafe(12)
    user = User(
        email=email or f"{reg_code.lower()}@mediate.com",
        hashed_password=hash_password(temp_pw),
        full_name=batch["emp_name"],
        phone=batch.get("phone"),
        role_id=role.id,
        registration_code=reg_code,
        force_password_change=True,
        is_active=True,
        is_deleted=False,
        created_by=admin_id,
    )
    db.add(user)
    db.flush()

    profile = EmployeeProfile(
        user=user,
        area_name=batch.get("hq_city"),
        city=batch.get("hq_city"),
        district=batch.get("district"),
        state=batch.get("state"),
        state_code=batch.get("state_code"),
        pincode=batch.get("pincode"),
        login_enabled=True,
        designation_status="VERIFIED",
    )
    db.add(profile)
    db.flush()
    return user, True


def _assign_customer(db, ctype: str, customer_id: int, employee_id: int, admin_id: int, now: datetime) -> str:
    fk = "doctor_id" if ctype == "DOCTOR" else "chemist_id"
    existing = (
        db.query(CustomerAssignment)
        .filter(
            CustomerAssignment.customer_type == ctype,
            getattr(CustomerAssignment, fk) == customer_id,
            CustomerAssignment.is_active == True,  # noqa: E712
        )
        .first()
    )
    if existing:
        if existing.employee_id == employee_id:
            return "already_assigned"
        existing.is_active = False
        existing.unassigned_at = now
        existing.unassigned_by = admin_id

    row = CustomerAssignment(
        customer_type=ctype,
        doctor_id=customer_id if ctype == "DOCTOR" else None,
        chemist_id=customer_id if ctype == "CHEMIST" else None,
        employee_id=employee_id,
        assigned_by=admin_id,
        assigned_at=now,
        is_active=True,
        is_deleted=False,
        assignment_source="ADMIN",
        notes="Imported and assigned from employees_doctors_chemists.json",
        created_by=admin_id,
    )
    db.add(row)
    db.flush()
    return "assigned"


def main() -> int:
    parser = argparse.ArgumentParser(description="Import and assign doctors & chemists from JSON.")
    parser.add_argument("--data", type=Path, default=DEFAULT_JSON, help="Path to JSON data file.")
    parser.add_argument("--apply", action="store_true", help="Commit changes to the database (default: dry-run).")
    args = parser.parse_args()

    if not args.data.exists():
        print(f"ERROR: Data file not found: {args.data}")
        return 1

    batches = json.loads(args.data.read_text(encoding="utf-8"))

    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.id == 1).first()
        admin_id = admin.id if admin else 1
        now = utc_now()

        terr_by_code = {t.code.strip().upper(): t.id for t in db.query(Territory).all() if t.code}
        area_by_name = {a.name.strip().upper(): a.id for a in db.query(Area).all() if a.name}

        for batch in batches:
            emp, user_created = _ensure_employee(db, batch, admin_id)
            terr_id = terr_by_code.get(batch["territory_code"].upper())
            if not terr_id:
                raise RuntimeError(f"Territory {batch['territory_code']!r} not found")

            doc_created = doc_updated = doc_assigned = doc_already = 0
            for r in batch.get("doctors", []):
                code = r["code"]
                raw_cat = (r.get("category") or "A").upper()
                category = raw_cat if raw_cat in VALID_CATEGORIES else "A"
                area_name = r.get("area")
                area_id = area_by_name.get(area_name.upper()) if area_name else None

                doc = db.query(Doctor).filter(Doctor.code == code).first()
                if doc:
                    doc.full_name = r["full_name"]
                    doc.qualification = r.get("qualification")
                    doc.specialization = r.get("specialization")
                    doc.category = category
                    doc.phone = r.get("phone")
                    doc.email = r.get("email")
                    doc.clinic_name = r.get("clinic_name")
                    doc.address = r.get("address")
                    doc.pincode = r.get("pincode")
                    doc.date_of_birth = _parse_iso_date(r.get("date_of_birth"))
                    doc.anniversary_date = _parse_iso_date(r.get("anniversary_date"))
                    doc.territory_id = terr_id
                    if area_id is not None:
                        doc.area_id = area_id
                    doc.is_active = True
                    doc.is_deleted = False
                    doc_updated += 1
                else:
                    doc = Doctor(
                        code=code,
                        full_name=r["full_name"],
                        qualification=r.get("qualification"),
                        specialization=r.get("specialization"),
                        category=category,
                        phone=r.get("phone"),
                        email=r.get("email"),
                        clinic_name=r.get("clinic_name"),
                        address=r.get("address"),
                        area_id=area_id,
                        territory_id=terr_id,
                        pincode=r.get("pincode"),
                        date_of_birth=_parse_iso_date(r.get("date_of_birth")),
                        anniversary_date=_parse_iso_date(r.get("anniversary_date")),
                        created_by=emp.id,
                        is_active=True,
                        is_deleted=False,
                    )
                    db.add(doc)
                    db.flush()
                    doc_created += 1

                res = _assign_customer(db, "DOCTOR", doc.id, emp.id, admin_id, now)
                if res == "assigned":
                    doc_assigned += 1
                else:
                    doc_already += 1

            chem_created = chem_updated = chem_assigned = chem_already = 0
            for r in batch.get("chemists", []):
                code = r["code"]
                area_name = r.get("area")
                area_id = area_by_name.get(area_name.upper()) if area_name else None

                chem = db.query(Chemist).filter(Chemist.code == code).first()
                if chem:
                    chem.shop_name = r["shop_name"]
                    chem.contact_person = r.get("contact_person")
                    chem.phone = r.get("phone")
                    chem.email = r.get("email")
                    chem.dl_number = r.get("dl_number")
                    chem.gstin = r.get("gstin")
                    chem.address = r.get("address")
                    chem.pincode = r.get("pincode")
                    chem.territory_id = terr_id
                    if area_id is not None:
                        chem.area_id = area_id
                    chem.is_active = True
                    chem.is_deleted = False
                    chem_updated += 1
                else:
                    chem = Chemist(
                        code=code,
                        shop_name=r["shop_name"],
                        contact_person=r.get("contact_person"),
                        phone=r.get("phone"),
                        email=r.get("email"),
                        dl_number=r.get("dl_number"),
                        gstin=r.get("gstin"),
                        address=r.get("address"),
                        area_id=area_id,
                        territory_id=terr_id,
                        pincode=r.get("pincode"),
                        created_by=emp.id,
                        is_active=True,
                        is_deleted=False,
                    )
                    db.add(chem)
                    db.flush()
                    chem_created += 1

                res = _assign_customer(db, "CHEMIST", chem.id, emp.id, admin_id, now)
                if res == "assigned":
                    chem_assigned += 1
                else:
                    chem_already += 1

            print(
                f"{emp.full_name} (id={emp.id}, code={emp.registration_code}, email={emp.email}, user_created={user_created}, terr={batch['territory_code']}): "
                f"DOCS[created={doc_created}, updated={doc_updated}, assigned={doc_assigned}, already={doc_already}] "
                f"CHEMS[created={chem_created}, updated={chem_updated}, assigned={chem_assigned}, already={chem_already}]"
            )

        if args.apply:
            db.commit()
            print("[APPLY] Committed all changes to database.")
        else:
            db.rollback()
            print("[DRY-RUN] Rolled back (no changes written). Pass --apply to commit.")
    finally:
        db.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
