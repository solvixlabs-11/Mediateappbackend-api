"""Give MED03 every Gujarat area and MED08 every Ahmedabad area. Dry run by default; writes only with --apply.

    python scripts/assign_gujarat_areas.py            # dry run: the plan and its plan_sha256
    python scripts/assign_gujarat_areas.py --list     # dry run that also prints every area
    python scripts/assign_gujarat_areas.py --apply --plan-hash <approved sha256> --backup-dir "<folder on the SQL Server machine>"

* Surat city is stored under Ahmedabad district in the master; the plan moves it to Surat district first, so that
  MED08 does not receive Surat.
* CHIKALI is also stored under Ahmedabad district but looks like Chikhli (Navsari). It is left as it is and is not
  given to MED08 until the owner decides; MED03 gets it with the rest of Gujarat.
* Only missing assignments are added, so a second run after new areas were added to the master is safe. Nothing is
  closed or deleted.
* --apply refuses unless the plan recomputed from the live database has exactly the approved hash (before AND after
  a verified backup). Everything is ONE transaction and is committed only if the end-state checks pass.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.client_hierarchy_cutover import backup_database, norm, q  # noqa: E402

ADMIN_CODE, STATE_CODE, AHMEDABAD_CODE = "MED01", "MED03", "MED08"
STATE, AHMEDABAD, SURAT = "GUJARAT", "AHMADABAD", "SURAT"
UNDECIDED_CITIES = {"CHIKALI"}
NOTE = "Gujarat area assignment"
CHUNK = 200  # AreaAssignmentCreate accepts at most 200 areas


# ------------------------------------------------------------------------------------------------ plan (read-only)
def build_plan(conn) -> dict:
    held: list[str] = []
    users = {u["code"]: u for u in q(conn, """
        SELECT u.id, UPPER(u.registration_code) AS code, u.full_name, r.code AS role
        FROM users u JOIN roles r ON r.id = u.role_id
        WHERE u.is_active = 1 AND u.is_deleted = 0 AND u.registration_code IS NOT NULL""")}
    for code, role in ((ADMIN_CODE, "ADMIN"), (STATE_CODE, "MANAGER"), (AHMEDABAD_CODE, "MANAGER")):
        if code not in users or users[code]["role"] != role:
            held.append(f"{code} is not an active {role}")

    states = [s for s in q(conn, "SELECT id, name FROM states WHERE is_deleted = 0") if norm(s["name"]) == STATE]
    if len(states) != 1:
        held.append(f"state {STATE} is not in the master exactly once")
    state_id = states[0]["id"] if len(states) == 1 else None
    districts = q(conn, "SELECT id, name FROM districts WHERE is_deleted = 0 AND state_id = :s", s=state_id)
    district_id: dict[str, int | None] = {}
    for name in (AHMEDABAD, SURAT):
        found = [d["id"] for d in districts if norm(d["name"]) == name]
        if len(found) != 1:
            held.append(f"district {name} is not in the master exactly once")
        district_id[name] = found[0] if len(found) == 1 else None

    areas = q(conn, """
        SELECT a.id, a.name, c.id AS city_id, c.name AS city, c.district_id
        FROM areas a JOIN cities c ON c.id = a.city_id
        WHERE a.is_deleted = 0 AND a.is_active = 1 AND c.is_deleted = 0 AND c.state_id = :s
        ORDER BY c.name, a.name, a.id""", s=state_id)
    in_ahmedabad = [a for a in areas if a["district_id"] is not None and a["district_id"] == district_id[AHMEDABAD]]
    moves = sorted({a["city_id"] for a in in_ahmedabad if norm(a["city"]) == SURAT})
    ahmedabad = [a for a in in_ahmedabad if norm(a["city"]) not in UNDECIDED_CITIES | {SURAT}]
    if not held and not ahmedabad:
        held.append("no Ahmedabad areas were found")

    people = {}
    for code, wanted in ((STATE_CODE, areas), (AHMEDABAD_CODE, ahmedabad)):
        user = users.get(code)
        open_ids = {r["area_id"] for r in q(conn, """
            SELECT area_id FROM employee_area_assignments WHERE employee_id = :e AND is_active = 1""",
                                            e=user["id"] if user else None)}
        ids = {a["id"] for a in wanted}
        people[code] = {
            "id": user["id"] if user else None, "name": user["full_name"] if user else "?",
            "wanted": sorted(ids), "add": sorted(ids - open_ids), "other": sorted(open_ids - ids),
        }
    plan = {
        "admin_id": users.get(ADMIN_CODE, {}).get("id"), "move_cities": moves, "surat_district": district_id[SURAT],
        "people": people, "held_for_owner": held,
        "areas": {str(a["id"]): f"{a['city'].strip()} / {a['name'].strip()}" for a in areas},
        "undecided": [f"{a['city'].strip()} / {a['name'].strip()}" for a in in_ahmedabad
                      if norm(a["city"]) in UNDECIDED_CITIES],
    }
    plan["plan_sha256"] = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan


def render(plan: dict, full: bool = False) -> str:
    out = [f"Move Surat city to Surat district: {len(plan['move_cities'])} city {plan['move_cities']}", ""]
    for code, p in plan["people"].items():
        out.append(f"{code} {p['name']}: {len(p['wanted'])} areas in total, {len(p['add'])} to add, "
                   f"{len(p['wanted']) - len(p['add'])} already there, {len(p['other'])} other areas left untouched")
        per_city = Counter(plan["areas"][str(i)].split(" / ")[0] for i in p["wanted"])
        if full:
            out += [f"    {plan['areas'][str(i)]}" for i in sorted(p["wanted"], key=lambda i: plan["areas"][str(i)])]
        elif code == AHMEDABAD_CODE:
            out += [f"    {c}: {n}" for c, n in per_city.most_common()]
    out += ["", f"Not given to {AHMEDABAD_CODE} until decided: {', '.join(plan['undecided']) or 'none'}"]
    out += ["HELD FOR THE OWNER:"] * bool(plan["held_for_owner"]) + [f"  - {h}" for h in plan["held_for_owner"]]
    return "\n".join([*out, "", f"plan_sha256: {plan['plan_sha256']}", "DRY RUN: nothing was written."])


# ------------------------------------------------------------------------------------------------ write + check
def execute(db, plan: dict) -> Counter:
    from app.modules.audit.service import AuditService
    from app.modules.employee_areas.schemas import AreaAssignmentCreate
    from app.modules.employee_areas.service import EmployeeAreaService
    from app.modules.masters.models import City
    from app.modules.users.models import User

    if plan["held_for_owner"]:
        raise RuntimeError("the plan still has items held for the owner")
    admin = db.get(User, plan["admin_id"])
    done: Counter = Counter()
    for city_id in plan["move_cities"]:
        city = db.get(City, city_id)
        before = city.district_id
        city.district_id = plan["surat_district"]
        city.updated_by = admin.id
        city.row_version = (city.row_version or 1) + 1
        AuditService.record(db, user_id=admin.id, module="MASTERS", action="UPDATE", entity_type="City",
                            entity_id=str(city_id),
                            summary=f"Moved city {city_id} from district {before} to {city.district_id}")
        done["cities_moved"] += 1
    for code, p in plan["people"].items():
        for i in range(0, len(p["add"]), CHUNK):
            res = EmployeeAreaService(db).assign(
                AreaAssignmentCreate(employee_id=p["id"], area_ids=p["add"][i:i + CHUNK], notes=NOTE), admin, commit=False)
            for r in res.results:
                done[f"{code}_{r.status}"] += 1
    db.flush()
    return done


def verify(db, plan: dict) -> list[str]:
    """Problems in the end state (empty = correct), read through the rule the Tour Plan itself uses."""
    from app.modules.employee_areas.service import active_assigned_area_ids

    after = build_plan(db.connection())
    bad = list(after["held_for_owner"])
    if after["move_cities"]:
        bad.append("Surat city is still under Ahmedabad district")
    for code, p in plan["people"].items():
        if after["people"][code]["add"] or after["people"][code]["wanted"] != p["wanted"]:
            bad.append(f"{code}: the assigned areas do not match the plan")
        got = active_assigned_area_ids(db, p["id"])
        if not set(p["wanted"]) <= got:
            bad.append(f"{code}: the Tour Plan would show only {len(got)} areas")
    return bad


def apply_plan(engine, plan: dict) -> tuple[Counter, list[str]]:
    from sqlalchemy.orm import Session

    with Session(bind=engine, autoflush=False) as db:
        done = execute(db, plan)
        bad = verify(db, plan)
        if bad:
            db.rollback()
        else:
            db.commit()
    return done, bad


def read_plan(engine) -> dict:
    with engine.connect() as conn:
        try:
            return build_plan(conn)
        finally:
            conn.rollback()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", action="store_true", help="print every area")
    ap.add_argument("--apply", action="store_true", help="write the plan (needs --plan-hash and --backup-dir)")
    ap.add_argument("--plan-hash", help="plan_sha256 of the dry run the owner approved")
    ap.add_argument("--backup-dir", help="folder ON THE SQL SERVER MACHINE for the verified backup")
    a = ap.parse_args()

    from app.db.session import engine

    plan = read_plan(engine)
    if not a.apply:
        print(f"Database: {engine.url.database}")
        print(render(plan, a.list))
        return 0
    if not a.plan_hash or not a.backup_dir:
        print("REFUSING: --apply needs --plan-hash (from the approved dry run) and --backup-dir.")
        return 4
    if plan["plan_sha256"] != a.plan_hash:
        print("REFUSING: --plan-hash does not match the current database. Run the dry run again.")
        return 2
    if plan["held_for_owner"]:
        print("REFUSING: items are still held for the owner:", *plan["held_for_owner"], sep="\n  - ")
        return 3
    print("backup:", backup_database(engine.url, a.backup_dir, "gujarat_areas"))
    if read_plan(engine)["plan_sha256"] != a.plan_hash:
        print("REFUSING: the database changed while the backup ran. Nothing was written.")
        return 2
    done, bad = apply_plan(engine, plan)
    if bad:
        print("ROLLED BACK: the end-state checks failed; nothing was written.", *bad, sep="\n  - ")
        return 6
    print("APPLIED in one transaction:", json.dumps(done))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
