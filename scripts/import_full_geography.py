"""Import clean, deduplicated geography & territory data from `scripts/geography_data.json`.

Self-contained (does NOT depend on external CSV files). DRY-RUN BY DEFAULT.

Usage:
    python scripts/import_full_geography.py
    python scripts/import_full_geography.py --apply
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.db.session import SessionLocal  # noqa: E402
from app.modules.masters.models import Area, City, District, TerritoryMaster  # noqa: E402


def norm(s: str | None) -> str:
    s = (s or "").strip().upper()
    s = re.sub(r"[.\s]+$", "", s)
    return re.sub(r"\s+", " ", s)


def main() -> int:
    parser = argparse.ArgumentParser(description="Import geography & territory data from JSON.")
    parser.add_argument(
        "--data",
        type=Path,
        default=Path(__file__).resolve().parent / "geography_data.json",
        help="Path to geography_data.json.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Commit changes to the database (default is dry-run).",
    )
    args = parser.parse_args()

    if not args.data.exists():
        print(f"ERROR: Data file not found: {args.data}")
        return 1

    data = json.loads(args.data.read_text(encoding="utf-8"))
    db = SessionLocal()
    try:
        states = {norm(r[1]): r[0] for r in db.execute(text("SELECT id, name FROM states WHERE is_deleted=0")).fetchall()}
        dists = {(r[1], norm(r[2])): r[0] for r in db.execute(text("SELECT id, state_id, name FROM districts WHERE is_deleted=0")).fetchall()}
        cities: dict[tuple[int, str], dict] = {}
        city_all_ids: dict[tuple[int, str], list[tuple[int, int | None]]] = {}
        for r in db.execute(text("SELECT id, state_id, name, district_id FROM cities WHERE is_deleted=0 ORDER BY id")).fetchall():
            key = (r[1], norm(r[2]))
            cities.setdefault(key, {"id": r[0], "district_id": r[3]})
            city_all_ids.setdefault(key, []).append((r[0], r[3]))
        areas: dict[tuple[int, str], dict] = {}
        for r in db.execute(text("SELECT id, city_id, name, pincode FROM areas WHERE is_deleted=0 ORDER BY id")).fetchall():
            areas.setdefault((r[1], norm(r[2])), {"id": r[0], "pincode": (r[3] or "").strip()})
        tms = {norm(r[0]) for r in db.execute(text("SELECT code FROM territory_masters WHERE is_deleted=0")).fetchall()}
        terrs = {r[1]: {"id": r[0], "state_id": r[2]} for r in db.execute(text("SELECT id, code, state_id FROM territories WHERE is_deleted=0")).fetchall()}

        new_dists, new_cities, upd_cities, new_areas, upd_areas, new_tms, upd_terrs = 0, 0, 0, 0, 0, 0, 0

        for d in data["districts"]:
            sid = states.get(norm(d["state"]))
            if not sid:
                continue
            key = (sid, norm(d["name"]))
            if key not in dists:
                new_dists += 1
                if args.apply:
                    obj = District(state_id=sid, name=d["name"], lgd_code=d.get("lgd_code"))
                    db.add(obj)
                    db.flush()
                    dists[key] = obj.id
                else:
                    dists[key] = -1

        for c in data["cities"]:
            sid = states.get(norm(c["state"]))
            if not sid:
                continue
            did = dists.get((sid, norm(c["district"]))) if c.get("district") else None
            key = (sid, norm(c["name"]))
            if key not in cities:
                new_cities += 1
                if args.apply:
                    obj = City(state_id=sid, name=c["name"], code=c.get("code"), district_id=did if did and did > 0 else None)
                    db.add(obj)
                    db.flush()
                    cities[key] = {"id": obj.id, "district_id": obj.district_id}
                    city_all_ids[key] = [(obj.id, obj.district_id)]
                else:
                    cities[key] = {"id": -1, "district_id": did}
            elif did is not None:
                for cid, existing_did in city_all_ids.get(key, []):
                    if existing_did is None:
                        upd_cities += 1
                        if args.apply and did > 0:
                            db.execute(text("UPDATE cities SET district_id = :did WHERE id = :cid AND district_id IS NULL"), {"did": did, "cid": cid})
                city_all_ids[key] = [(cid, did) for cid, _ in city_all_ids.get(key, [])]

        for a in data["areas"]:
            sid = states.get(norm(a["state"]))
            if not sid:
                continue
            city_info = cities.get((sid, norm(a["city"])))
            if not city_info:
                continue
            cid = city_info["id"]
            key = (cid, norm(a["name"]))
            pin = (a.get("pincode") or "").strip() or None
            if cid < 0 or key not in areas:
                new_areas += 1
                if args.apply and cid > 0:
                    db.add(Area(city_id=cid, name=a["name"], pincode=pin))
                    areas[key] = {"id": -1, "pincode": pin or ""}
            elif pin and not areas[key]["pincode"]:
                upd_areas += 1
                if args.apply:
                    db.execute(text("UPDATE areas SET pincode = :pin WHERE id = :aid"), {"pin": pin, "aid": areas[key]["id"]})

        for tm in data["territory_masters"]:
            if norm(tm["code"]) not in tms:
                new_tms += 1
                if args.apply:
                    db.add(TerritoryMaster(
                        code=tm["code"],
                        name=tm["name"],
                        remarks=tm.get("remarks"),
                        is_pool=bool(tm.get("is_pool", False)),
                        ref_unique_code=tm.get("ref_unique_code"),
                    ))
                    tms.add(norm(tm["code"]))

        for tf in data["territory_state_fixes"]:
            t = terrs.get(tf["code"])
            sid = states.get(norm(tf["state"]))
            if t and sid and t["state_id"] is None:
                upd_terrs += 1
                if args.apply:
                    db.execute(text("UPDATE territories SET state_id = :sid WHERE id = :tid AND state_id IS NULL"), {"sid": sid, "tid": t["id"]})

        print(
            f"Summary -> districts: +{new_dists} | cities: +{new_cities}, district_id_backfill: {upd_cities} | "
            f"areas: +{new_areas}, pincode_backfill: {upd_areas} | territory_masters: +{new_tms} | "
            f"territories_state_backfill: {upd_terrs}"
        )
        if args.apply:
            db.commit()
            print("APPLIED: Committed to database.")
        else:
            print("DRY RUN ONLY - pass --apply to write to database.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
