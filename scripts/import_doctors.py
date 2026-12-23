"""Import doctors from `scripts/doctors_data.json` into the `doctors` table.

DRY-RUN BY DEFAULT (never writes to DB unless `--apply` is passed).

Usage:
    python scripts/import_doctors.py
    python scripts/import_doctors.py --apply --deactivate-others
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

# Ensure project root is on sys.path when invoked as `python scripts/import_doctors.py`
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.session import SessionLocal  # noqa: E402
from app.modules.customers.models import Doctor  # noqa: E402
from app.modules.masters.models import Area  # noqa: E402
from app.modules.territories.models import Territory  # noqa: E402

TERRITORY_CODE_ALIASES: dict[str, str] = {
    "9": "GJ-AHMEDABAD",
}
TERRITORY_NAME_ALIASES: dict[str, str] = {
    "SATELITTE HQ": "GJ-AHMEDABAD",
    "SATELLITE HQ": "GJ-AHMEDABAD",
}
VALID_CATEGORIES: set[str] = {"A+", "A", "B", "C"}


def _parse_iso_date(val: str | None) -> date | None:
    return date.fromisoformat(val) if val else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Import doctors from JSON into `doctors` table.")
    parser.add_argument(
        "--data",
        type=Path,
        default=Path(__file__).resolve().parent / "doctors_data.json",
        help="Path to the doctors JSON data file.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually commit changes to the database (default is dry-run).",
    )
    parser.add_argument(
        "--deactivate-others",
        action="store_true",
        help="Soft-delete/deactivate existing doctors not present in the dataset.",
    )
    args = parser.parse_args()

    if not args.data.exists():
        print(f"ERROR: Data file not found: {args.data}")
        return 1

    rows: list[dict[str, str | None]] = json.loads(args.data.read_text(encoding="utf-8"))
    print(f"Loaded {len(rows)} doctors from {args.data.name}")

    db = SessionLocal()
    try:
        territories = db.query(Territory).all()
        terr_by_code = {t.code.strip().upper(): t.id for t in territories if t.code}
        terr_by_name = {t.name.strip().upper(): t.id for t in territories if t.name}

        areas = db.query(Area).all()
        area_by_name = {a.name.strip().upper(): a.id for a in areas if a.name}

        created = 0
        updated = 0
        imported_codes: set[str] = set()

        for row in rows:
            code = row["code"]
            assert code is not None
            imported_codes.add(code)

            terr_code = row.get("terr_code")
            terr_name = row.get("terr_name")
            territory_id = None
            if terr_code and terr_code.upper() in terr_by_code:
                territory_id = terr_by_code[terr_code.upper()]
            elif terr_name and terr_name.upper() in terr_by_name:
                territory_id = terr_by_name[terr_name.upper()]
            elif terr_code and terr_code.upper() in TERRITORY_CODE_ALIASES:
                territory_id = terr_by_code.get(TERRITORY_CODE_ALIASES[terr_code.upper()])
            elif terr_name and terr_name.upper() in TERRITORY_NAME_ALIASES:
                territory_id = terr_by_code.get(TERRITORY_NAME_ALIASES[terr_name.upper()])

            raw_cat = (row.get("category") or "A").upper()
            category = raw_cat if raw_cat in VALID_CATEGORIES else "A"

            area_name = row.get("area")
            area_id = area_by_name.get(area_name.upper()) if area_name else None

            dob = _parse_iso_date(row.get("dob"))
            anniv = _parse_iso_date(row.get("anniv"))

            existing = db.query(Doctor).filter(Doctor.code == code).first()
            if existing:
                existing.full_name = row["full_name"] or ""
                existing.qualification = row.get("qualification")
                existing.specialization = row.get("specialization")
                existing.category = category
                existing.phone = row.get("phone")
                existing.email = row.get("email")
                existing.clinic_name = row.get("clinic_name")
                existing.address = row.get("address")
                existing.pincode = row.get("pincode")
                existing.date_of_birth = dob
                existing.anniversary_date = anniv
                if territory_id is not None:
                    existing.territory_id = territory_id
                if area_id is not None:
                    existing.area_id = area_id
                existing.is_active = True
                existing.is_deleted = False
                updated += 1
            else:
                db.add(
                    Doctor(
                        code=code,
                        full_name=row["full_name"] or "",
                        qualification=row.get("qualification"),
                        specialization=row.get("specialization"),
                        category=category,
                        phone=row.get("phone"),
                        email=row.get("email"),
                        clinic_name=row.get("clinic_name"),
                        address=row.get("address"),
                        area_id=area_id,
                        territory_id=territory_id,
                        pincode=row.get("pincode"),
                        date_of_birth=dob,
                        anniversary_date=anniv,
                        is_active=True,
                        is_deleted=False,
                    )
                )
                created += 1

        deactivated = 0
        if args.deactivate_others:
            others = db.query(Doctor).filter(Doctor.code.notin_(imported_codes), Doctor.is_deleted == False).all()  # noqa: E712
            for doc in others:
                doc.is_active = False
                doc.is_deleted = True
                deactivated += 1

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"[{mode}] Summary: created={created}, updated={updated}, deactivated={deactivated}")

        if args.apply:
            db.commit()
            print("Committed changes to database.")
        else:
            db.rollback()
            print("Dry-run complete (no changes written). Pass --apply to commit.")

    finally:
        db.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
