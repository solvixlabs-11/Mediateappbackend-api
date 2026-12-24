"""Import chemists from `scripts/chemists_data.json` into the `chemists` table.

DRY-RUN BY DEFAULT (never writes to DB unless `--apply` is passed).

Usage:
    python scripts/import_chemists.py
    python scripts/import_chemists.py --apply --deactivate-others
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.session import SessionLocal  # noqa: E402
from app.modules.customers.models import Chemist  # noqa: E402
from app.modules.masters.models import Area  # noqa: E402
from app.modules.territories.models import Territory  # noqa: E402

TERRITORY_CODE_ALIASES: dict[str, str] = {
    "9": "GJ-AHMEDABAD",
}
TERRITORY_NAME_ALIASES: dict[str, str] = {
    "SATELITTE HQ": "GJ-AHMEDABAD",
    "SATELLITE HQ": "GJ-AHMEDABAD",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Import chemists from JSON into `chemists` table.")
    parser.add_argument(
        "--data",
        type=Path,
        default=Path(__file__).resolve().parent / "chemists_data.json",
        help="Path to the chemists JSON data file.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually commit changes to the database (default is dry-run).",
    )
    parser.add_argument(
        "--deactivate-others",
        action="store_true",
        help="Soft-delete/deactivate existing chemists not present in the dataset.",
    )
    args = parser.parse_args()

    if not args.data.exists():
        print(f"ERROR: Data file not found: {args.data}")
        return 1

    rows: list[dict[str, str | None]] = json.loads(args.data.read_text(encoding="utf-8"))
    print(f"Loaded {len(rows)} chemists from {args.data.name}")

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

            area_name = row.get("area")
            area_id = area_by_name.get(area_name.upper()) if area_name else None

            existing = db.query(Chemist).filter(Chemist.code == code).first()
            if existing:
                existing.shop_name = row["shop_name"] or ""
                existing.contact_person = row.get("contact_person")
                existing.phone = row.get("phone")
                existing.email = row.get("email")
                existing.dl_number = row.get("dl_number")
                existing.gstin = row.get("gstin")
                existing.address = row.get("address")
                existing.pincode = row.get("pincode")
                if territory_id is not None:
                    existing.territory_id = territory_id
                if area_id is not None:
                    existing.area_id = area_id
                existing.is_active = True
                existing.is_deleted = False
                updated += 1
            else:
                db.add(
                    Chemist(
                        code=code,
                        shop_name=row["shop_name"] or "",
                        contact_person=row.get("contact_person"),
                        phone=row.get("phone"),
                        email=row.get("email"),
                        dl_number=row.get("dl_number"),
                        gstin=row.get("gstin"),
                        address=row.get("address"),
                        area_id=area_id,
                        territory_id=territory_id,
                        pincode=row.get("pincode"),
                        is_active=True,
                        is_deleted=False,
                    )
                )
                created += 1

        deactivated = 0
        if args.deactivate_others:
            others = db.query(Chemist).filter(Chemist.code.notin_(imported_codes), Chemist.is_deleted == False).all()  # noqa: E712
            for ch in others:
                ch.is_active = False
                ch.is_deleted = True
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
