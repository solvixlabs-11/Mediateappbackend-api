"""Geography import: States (LGD) + Districts + Cities + Areas from the client Excel. DRY-RUN BY DEFAULT.

    python scripts/import_geography.py                      # dry run (read-only, writes reports only)
    python scripts/import_geography.py --apply --plan-hash <sha256 printed by the dry run>

Rules
* Dry run only SELECTs; it never adds, flushes or commits. It prints the target DB identity
  (dialect/host/database - never credentials).
* --apply needs the hash of a dry-run plan generated from the CURRENT database state, so the
  reviewed plan is exactly what is executed. One transaction; any error rolls everything back.
* Source of truth is the client's Excel: each row has its own Area, PIN, City and District, so the
  Area->City link is the client's own (never inferred from names or PINs).
* State comes ONLY from the LGD list (seed/data/lgd) via the client's district, or from an alias a
  human approved (approved=YES in seed/data/client_geo/district_alias_proposed.csv). Never guessed.
* Client spelling is preserved. Records are never deduplicated by name alone: cities are keyed on
  (state, name), areas on (city, name, PIN). Exact repeats are reported, not silently dropped.
* Territory master, employees, customers and Tour Plan tables are never touched.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LGD = ROOT / "seed" / "data" / "lgd"
SRC = ROOT / "seed" / "data" / "client_geo"
REPORTS = ROOT / "reports" / "geography"

# ISO 3166-2:IN codes, used only as the short `states.code` for States that do not exist yet.
ISO = {
    "ANDAMAN AND NICOBAR ISLANDS": "AN", "ANDHRA PRADESH": "AP", "ARUNACHAL PRADESH": "AR", "ASSAM": "AS",
    "BIHAR": "BR", "CHANDIGARH": "CH", "CHHATTISGARH": "CG", "DELHI": "DL", "GOA": "GA", "GUJARAT": "GJ",
    "HARYANA": "HR", "HIMACHAL PRADESH": "HP", "JAMMU AND KASHMIR": "JK", "JHARKHAND": "JH", "KARNATAKA": "KA",
    "KERALA": "KL", "LADAKH": "LA", "LAKSHADWEEP": "LD", "MADHYA PRADESH": "MP", "MAHARASHTRA": "MH",
    "MANIPUR": "MN", "MEGHALAYA": "ML", "MIZORAM": "MZ", "NAGALAND": "NL", "ODISHA": "OD", "PUDUCHERRY": "PY",
    "PUNJAB": "PB", "RAJASTHAN": "RJ", "SIKKIM": "SK", "TAMIL NADU": "TN", "TELANGANA": "TS",
    "THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU": "DH", "TRIPURA": "TR", "UTTARAKHAND": "UK",
    "UTTAR PRADESH": "UP", "WEST BENGAL": "WB",
}
# Indian postal circles (first two PIN digits) per State. Used ONLY to flag a PIN that looks
# inconsistent with the resolved State; it never links or moves a record.
PIN_PREFIX = {
    "GUJARAT": range(36, 40), "ODISHA": range(75, 78), "UTTAR PRADESH": range(20, 29), "UTTARAKHAND": range(24, 27),
    "JHARKHAND": range(81, 84), "BIHAR": range(80, 86), "CHHATTISGARH": range(49, 50), "WEST BENGAL": range(70, 75),
    "DELHI": range(11, 12), "HARYANA": range(12, 15), "PUNJAB": range(14, 17), "RAJASTHAN": range(30, 35),
    "MADHYA PRADESH": range(45, 49), "MAHARASHTRA": range(40, 45), "GOA": range(40, 41), "KARNATAKA": range(56, 60),
    "TAMIL NADU": range(60, 66), "KERALA": range(67, 70), "TELANGANA": range(50, 51), "ANDHRA PRADESH": range(51, 54),
    "ASSAM": range(78, 79), "HIMACHAL PRADESH": range(17, 18),
    "THE DADRA AND NAGAR HAVELI AND DAMAN AND DIU": range(39, 40),
}
# Owner decision: street/road/address rows ARE imported; institutions and garbage stay held.
HELD_AREA_CATEGORIES = {"institution", "garbage"}
EXCLUDED_CITY_NAMES = {"STATION ROAD"}  # owner decision: not a valid city
PIN_RE = re.compile(r"[1-9]\d{5}")
BAD_CITY_RE = re.compile(r"[,+|?/\d]")
INSTITUTION_RE = re.compile(r"HOSPITAL|CLINIC|NURSING|MEDICAL|DIAGNOSTIC|PATHOLOG|LABORATOR|CHEMIST|PHARMA")
STREET_RE = re.compile(r"\bNEAR\b|\bOPP\b|\bOPPOSITE\b|\bROAD\b|\bMARG\b|\bSTREET\b|\bLANE\b|^\d[\dA-Z/\-]*[ ,.]")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).upper()


def title_state(name: str) -> str:
    return " ".join(w.lower() if w in {"AND", "THE"} else w.capitalize() for w in name.split())


def read_csv(p: Path):
    with open(p, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def load_lgd():
    states = {norm(r["State Name"]): {"lgd_code": r["State Code"], "name": norm(r["State Name"])} for r in read_csv(LGD / "states.csv")}
    by_district: dict[str, list[dict]] = defaultdict(list)
    for r in read_csv(LGD / "districts.csv"):
        by_district[norm(r["District Name"])].append(
            {"state": norm(r["State Name"]), "district_code": r["District Code"], "district": norm(r["District Name"])}
        )
    return states, by_district


def load_approved_aliases(by_district):
    """Only rows explicitly marked approved=YES in the reviewed alias file. Nothing is inferred."""
    p = SRC / "district_alias_proposed.csv"
    out, unusable = {}, []
    if not p.exists():
        return out, unusable
    for r in read_csv(p):
        if r["approved"].strip().upper() != "YES":
            continue
        tgt = [x for x in by_district.get(norm(r["proposed_lgd_district"]), []) if x["state"] == norm(r["proposed_state"])]
        if len(tgt) != 1:
            unusable.append(r["client_district"])
            continue
        out[norm(r["client_district"])] = tgt[0]
    return out, unusable


def load_rows():
    return read_csv(SRC / "client_areas_source.csv")


def resolve_pairs(rows, lgd_states, by_district, aliases):
    """Resolve each distinct (city, district) pair to a State. Returns {pair: resolution dict}."""
    pairs: dict[tuple, list] = defaultdict(list)
    for r in rows:
        pairs[(norm(r["city"]), norm(r["district"]))].append(int(r["excel_row"]))
    all_districts = list(by_district)
    res = {}
    for (city, district), refs in sorted(pairs.items()):
        base = {"city": city, "district": district, "occurrences": len(refs), "first_row": refs[0]}
        flags = []
        if not city or BAD_CITY_RE.search(city):
            flags.append("city_not_a_single_clean_name")
        if district in lgd_states:
            flags.append("district_is_a_state_name")
        cands = by_district.get(district, [])
        if flags:
            res[(city, district)] = {**base, "resolved": False, "reason": ",".join(flags), "suggestions": []}
        elif len(cands) == 1:
            res[(city, district)] = {**base, **cands[0], "resolved": True, "alias_used": ""}
        elif not cands and district in aliases:
            a = aliases[district]
            res[(city, district)] = {**base, **a, "resolved": True, "alias_used": f"{district} -> {a['district']}"}
        elif len(cands) > 1:
            res[(city, district)] = {**base, "resolved": False, "reason": "district_name_in_multiple_states",
                                     "suggestions": sorted({c["state"] for c in cands})}
        else:
            sug = difflib.get_close_matches(district, all_districts, n=3, cutoff=0.8)
            res[(city, district)] = {**base, "resolved": False, "reason": "district_not_in_lgd",
                                     "suggestions": [f"{s} ({by_district[s][0]['state']})" if len(by_district[s]) == 1 else s for s in sug]}
    return res


def classify_area(name: str) -> tuple[str, str]:
    """(category, keyword). Flags only; the owner decides what to do with flagged rows."""
    up = norm(name)
    if not up or "?" in up or not re.search(r"[A-Z]", up):
        return "garbage", ""
    m = INSTITUTION_RE.search(up)
    if m:
        return "institution", m.group(0)
    m = STREET_RE.search(up)
    if m:
        return "address_or_street", m.group(0).strip()
    return "", ""


def pin_status(pin: str) -> str:
    return "missing" if not pin else "valid" if PIN_RE.fullmatch(pin) else "invalid"


def db_identity(bind):
    """Target DB identity without credentials."""
    u = bind.url
    return {"dialect": u.get_backend_name(), "host": u.host, "port": u.port, "database": u.database}


def read_existing(db):
    """SELECT-only read of what the target DB already holds (no commit, rollback or close)."""
    from sqlalchemy import select

    from app.modules.masters.models import Area, City, MasterItem, State

    states = {norm(s.name): {"id": s.id, "code": s.code} for s in db.execute(select(State)).scalars()}
    cities = {(c.state_id, norm(c.name)): c.id for c in db.execute(select(City)).scalars()}
    items = list(db.execute(select(MasterItem).where(MasterItem.type == "DISTRICT")).scalars())
    areas = {(a.city_id, norm(a.name), (a.pincode or "").strip()) for a in db.execute(select(Area)).scalars()}
    return {"states": states, "cities": cities, "district_codes": {norm(m.code) for m in items},
            "district_names": {norm(m.name) for m in items}, "areas": areas}


def db_snapshot():
    """Read-only look at the target DB using its own session. Returns (identity, existing)."""
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        identity = db_identity(db.get_bind())
        existing = read_existing(db)
        db.rollback()
    finally:
        db.close()
    return identity, existing


def plan_hash_of(identity, state_ops, dist_ops, city_ops, area_ops):
    plan = {"db": identity, "states": state_ops, "districts": dist_ops, "cities": city_ops, "areas": area_ops}
    return hashlib.sha256(json.dumps(plan, sort_keys=True, default=str).encode()).hexdigest()


def compute_plan(db):
    """Full plan against the session's database. Reads only. Returns a dict."""
    lgd_states, by_district = load_lgd()
    aliases, _ = load_approved_aliases(by_district)
    rows = load_rows()
    pair_res = resolve_pairs(rows, lgd_states, by_district, aliases)
    identity = db_identity(db.get_bind())
    existing = read_existing(db)
    state_ops, dist_ops, city_ops, area_ops, review = build_plan(lgd_states, pair_res, rows, existing)
    return {"identity": identity, "state_ops": state_ops, "dist_ops": dist_ops, "city_ops": city_ops,
            "area_ops": area_ops, "review": review,
            "hash": plan_hash_of(identity, state_ops, dist_ops, city_ops, area_ops)}


def build_plan(lgd_states, pair_res, rows, existing):
    # States: all 36 LGD States (complete State master); existing ones matched by name.
    state_ops, taken = [], {v["code"].upper() for v in existing["states"].values()}
    for key in sorted(lgd_states):
        if key in existing["states"]:
            state_ops.append({"op": "skip_exists", "name": key, "id": existing["states"][key]["id"]})
        elif ISO[key] in taken:
            state_ops.append({"op": "conflict_code", "name": key, "code": ISO[key]})
        else:
            taken.add(ISO[key])
            state_ops.append({"op": "insert", "name": title_state(key), "code": ISO[key], "key": key})

    # Per-row analysis -> area review records
    review, area_ops, seen_area = [], [], {}
    city_keys: dict[tuple, str] = {}  # (state, city) -> first district (for the city op)
    pins_by_state: dict[str, set] = defaultdict(set)
    for r in rows:
        p = pair_res[(norm(r["city"]), norm(r["district"]))]
        if p["resolved"] and norm(r["city"]) not in EXCLUDED_CITY_NAMES and r["pincode"].strip():
            pins_by_state[r["pincode"].strip()].add(p["state"])
    for r in rows:
        city, district = norm(r["city"]), norm(r["district"])
        name, pin = re.sub(r"\s+", " ", r["area"]).strip(), r["pincode"].strip()
        p = pair_res[(city, district)]
        ps = pin_status(pin)
        cat, kw = classify_area(name)
        pflags = []
        if ps == "valid":
            if p["resolved"] and p["state"] in PIN_PREFIX and int(pin[:2]) not in PIN_PREFIX[p["state"]]:
                pflags.append("pin_prefix_inconsistent_with_state")
            if len(pins_by_state.get(pin, ())) > 1:
                pflags.append("pin_used_under_multiple_states")
        rec = {"excel_row": r["excel_row"], "area": name, "pincode": pin, "source_city": r["city"], "source_district": r["district"],
               "resolved_state": p.get("state", ""), "lgd_district": p.get("district", "") if p["resolved"] else "",
               "alias_used": p.get("alias_used", ""), "resolved_city": "", "resolved_city_id": "",
               "pin_status": ps, "pin_flags": "|".join(pflags), "non_geographic": cat, "non_geographic_keyword": kw,
               "mapping_status": "", "reason": "", "duplicate_of_row": ""}
        if city in EXCLUDED_CITY_NAMES:
            rec.update(mapping_status="EXCLUDED_CITY", reason="city excluded by owner decision (not a valid city)")
        elif not p["resolved"]:
            rec.update(mapping_status="UNRESOLVED_CITY", reason=p["reason"])
        else:
            st = existing["states"].get(p["state"])
            cid = existing["cities"].get((st["id"], city)) if st else None
            rec["resolved_city"], rec["resolved_city_id"] = city, (cid if cid else "NEW")
            city_keys.setdefault((p["state"], city), district)
            if len(name) > 100:
                rec.update(mapping_status="HELD_NAME_TOO_LONG", reason="area name over 100 characters")
            elif cat in HELD_AREA_CATEGORIES:
                rec.update(mapping_status="HELD_NON_GEOGRAPHIC", reason=f"{cat}" + (f" ({kw})" if kw else ""))
            elif ps == "invalid":
                rec.update(mapping_status="HELD_INVALID_PIN", reason=f"PIN '{pin}' is not a 6-digit Indian PIN")
            elif "pin_used_under_multiple_states" in pflags:
                rec.update(mapping_status="HELD_SUSPECT_PIN", reason=f"PIN {pin} appears under several States (likely client fill-down); held by owner decision")
            else:
                key = (p["state"], city, norm(name), pin)
                if key in seen_area:
                    rec.update(mapping_status="DUPLICATE_IN_SOURCE", reason="same city, area name and PIN as an earlier row",
                               duplicate_of_row=seen_area[key])
                elif cid and (cid, norm(name), pin) in existing["areas"]:
                    seen_area[key] = r["excel_row"]
                    rec.update(mapping_status="EXISTS_IN_DB", reason="area already exists under this city")
                else:
                    seen_area[key] = r["excel_row"]
                    rec.update(mapping_status="MAPPED", reason="")
                    area_ops.append({"op": "insert", "state": p["state"], "city": city, "name": name, "pincode": pin,
                                     "excel_row": int(r["excel_row"])})
        review.append(rec)

    # Same area name + city with differing PINs (kept as separate areas, reported)
    names = defaultdict(set)
    for rec in review:
        if rec["mapping_status"] == "MAPPED":
            names[(rec["resolved_state"], rec["resolved_city"], norm(rec["area"]))].add(rec["pincode"])
    for rec in review:
        if rec["mapping_status"] == "MAPPED" and len(names[(rec["resolved_state"], rec["resolved_city"], norm(rec["area"]))]) > 1:
            rec["pin_flags"] = "|".join(filter(None, [rec["pin_flags"], "same_area_name_with_different_pins_in_city"]))

    # Districts (flat master_items type DISTRICT, description = State name - existing web convention)
    dist_ops, seen = [], set()
    for p in pair_res.values():
        if not p["resolved"]:
            continue
        code = f"LGD{p['district_code']}"
        if code in seen:
            continue
        seen.add(code)
        if code in existing["district_codes"] or p["district"] in existing["district_names"]:
            dist_ops.append({"op": "skip_exists", "code": code, "name": p["district"]})
        else:
            dist_ops.append({"op": "insert", "code": code, "name": p["district"], "state": p["state"]})
    dist_ops.sort(key=lambda o: o["code"])

    # Cities keyed on (state, name): only for resolved, non-excluded cities
    city_ops = []
    for (state, city), district in sorted(city_keys.items()):
        st = existing["states"].get(state)
        if st and (st["id"], city) in existing["cities"]:
            city_ops.append({"op": "skip_exists", "state": state, "name": city})
        else:
            city_ops.append({"op": "insert", "state": state, "name": city, "district": district})
    return state_ops, dist_ops, city_ops, area_ops, review


def summarise(ops):
    return dict(Counter(o["op"] for o in ops))


def write_plan(db, state_ops, dist_ops, city_ops, area_ops):
    """INSERT the plan on the given session (flushes only; the caller commits or rolls back)."""
    from sqlalchemy import select

    from app.modules.masters.models import Area, City, MasterItem, State

    for o in state_ops:
        if o["op"] == "insert":
            db.add(State(name=o["name"], code=o["code"]))
    db.flush()
    sid = {norm(s.name): s.id for s in db.execute(select(State)).scalars()}
    for o in dist_ops:
        if o["op"] == "insert":
            db.add(MasterItem(type="DISTRICT", code=o["code"], name=o["name"][:100],
                              description=title_state(o["state"])[:255], sort_order=0))
    for o in city_ops:
        if o["op"] == "insert":
            db.add(City(state_id=sid[o["state"]], name=o["name"][:100]))
    db.flush()
    cid = {(c.state_id, norm(c.name)): c.id for c in db.execute(select(City)).scalars()}
    for o in area_ops:
        db.add(Area(city_id=cid[(sid[o["state"]], o["city"])], name=o["name"], pincode=o["pincode"] or None))
    db.flush()


def apply_plan(state_ops, dist_ops, city_ops, area_ops):
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        write_plan(db, state_ops, dist_ops, city_ops, area_ops)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def write_csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan-hash")
    a = ap.parse_args()

    lgd_states, by_district = load_lgd()
    aliases, alias_unusable = load_approved_aliases(by_district)
    rows = load_rows()
    pair_res = resolve_pairs(rows, lgd_states, by_district, aliases)
    identity, existing = db_snapshot()
    state_ops, dist_ops, city_ops, area_ops, review = build_plan(lgd_states, pair_res, rows, existing)

    plan_hash = plan_hash_of(identity, state_ops, dist_ops, city_ops, area_ops)

    resolved = [p for p in pair_res.values() if p["resolved"]]
    unresolved = [p for p in pair_res.values() if not p["resolved"]]
    status = Counter(x["mapping_status"] for x in review)
    ins = lambda ops: sum(o["op"] == "insert" for o in ops)  # noqa: E731
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "mode": "APPLY" if a.apply else "DRY_RUN",
        "target_db": identity,
        "plan_hash": plan_hash,
        "source": {"excel_rows": len(rows), "unique_city_district_pairs": len(pair_res)},
        "approved_aliases": {"loaded": len(aliases), "unusable_target_missing_in_lgd": alias_unusable,
                             "pairs_resolved_via_alias": sum(1 for p in resolved if p["alias_used"]),
                             "excel_rows_resolved_via_alias": sum(p["occurrences"] for p in resolved if p["alias_used"])},
        "existing_counts": {"states": len(existing["states"]), "districts_master_items": len(existing["district_codes"]),
                            "cities": len(existing["cities"]), "areas": len(existing["areas"])},
        "plan": {"states": summarise(state_ops), "districts": summarise(dist_ops), "cities": summarise(city_ops),
                 "areas": {"insert": len(area_ops)}},
        "expected_final_counts": {"states": len(existing["states"]) + ins(state_ops),
                                  "districts_master_items": len(existing["district_codes"]) + ins(dist_ops),
                                  "cities": len(existing["cities"]) + ins(city_ops),
                                  "areas": len(existing["areas"]) + len(area_ops)},
        "city_district_pairs": {"resolved": len(resolved), "unresolved": len(unresolved),
                                "unresolved_by_reason": dict(Counter(u["reason"] for u in unresolved))},
        "area_rows_by_status": dict(status),
        "area_quality_flags": {
            "pin_status_all_rows": dict(Counter(x["pin_status"] for x in review)),
            "pin_prefix_inconsistent_with_state": sum("pin_prefix_inconsistent_with_state" in x["pin_flags"] for x in review),
            "pin_used_under_multiple_states": sum("pin_used_under_multiple_states" in x["pin_flags"] for x in review),
            "same_area_name_with_different_pins_in_city": sum("same_area_name_with_different_pins_in_city" in x["pin_flags"] for x in review),
            "non_geographic_by_category": dict(Counter(x["non_geographic"] for x in review if x["non_geographic"])),
            "mapped_areas_with_missing_pin": sum(1 for x in review if x["mapping_status"] == "MAPPED" and x["pin_status"] == "missing"),
        },
        "samples": {"state_inserts": [o for o in state_ops if o["op"] == "insert"][:3],
                    "city_inserts": [o for o in city_ops if o["op"] == "insert"][:5],
                    "area_inserts": area_ops[:8]},
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "import_preview.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    cols = ["excel_row", "area", "pincode", "source_city", "source_district", "resolved_city_id", "resolved_city",
            "resolved_state", "lgd_district", "alias_used", "mapping_status", "reason", "duplicate_of_row",
            "pin_status", "pin_flags", "non_geographic", "non_geographic_keyword"]
    write_csv(REPORTS / "area_city_mapping_review.csv", cols, [[x[c] for c in cols] for x in review])
    write_csv(REPORTS / "area_flags_pin.csv", cols,
              [[x[c] for c in cols] for x in review if x["pin_status"] != "valid" or x["pin_flags"]])
    write_csv(REPORTS / "area_flags_non_geographic.csv", cols, [[x[c] for c in cols] for x in review if x["non_geographic"]])
    write_csv(REPORTS / "unresolved_city_district.csv",
              ["city", "district", "occurrences", "first_excel_row", "reason", "suggestions(not imported)"],
              [[u["city"], u["district"], u["occurrences"], u["first_row"], u["reason"], "; ".join(u["suggestions"])] for u in unresolved])
    write_csv(REPORTS / "resolved_city_state.csv",
              ["city", "district", "state_from_lgd", "lgd_district", "lgd_district_code", "alias_used", "occurrences", "first_excel_row"],
              [[p["city"], p["district"], p["state"], p["district"], p["district_code"], p["alias_used"], p["occurrences"], p["first_row"]] for p in resolved])
    (REPORTS / "area_staging.csv").unlink(missing_ok=True)  # superseded by area_city_mapping_review.csv

    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, indent=2, default=str))
    if not a.apply:
        print("\nDRY RUN - nothing was written to the database. Reports in", REPORTS)
        return 0
    if a.plan_hash != plan_hash:
        print("REFUSING to apply: --plan-hash does not match the current plan (database or sources changed).")
        return 2
    apply_plan(state_ops, dist_ops, city_ops, area_ops)
    print("APPLIED in one transaction.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
