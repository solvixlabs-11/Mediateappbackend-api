"""Import the 26 Gujarat stockists and assign them by hierarchy. Dry run by default; writes only with --apply.

    python scripts/import_gujarat_stockists.py                         # dry run: the plan and its plan_sha256
    python scripts/import_gujarat_stockists.py --add-missing-cities    # dry run that also adds a missing city
    python scripts/import_gujarat_stockists.py --apply --plan-hash <approved sha256> --backup-dir "<folder on the SQL Server machine>"

(--add-missing-cities must be repeated with --apply when the approved plan used it.)

Owner's rule: the 9 Ahmedabad stockists belong to MED08; the other 17 belong directly to MED03, never to local
staff. MED08 reports to MED03, so MED03 sees all 26 through the reporting line.

* Only the name and the city are known, so every other field stays empty. The city is stored as the area that has
  the city's own name inside that city (stockists have no city column); an area is never guessed.
* An existing live stockist with the same name in the same city is reused, never copied. One that is assigned to
  somebody else, or that only looks similar, is held for the owner. Nothing is ever reassigned, edited or deleted.
* --apply refuses unless nothing is held and the plan recomputed from the live database has exactly the approved
  hash (before AND after a verified backup). It writes through the application's own services in ONE transaction,
  checks the end state inside it and commits only if every check passes.

The dry run sends only SELECT statements (each is checked) and rolls back.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.client_hierarchy_cutover import backup_database, norm, q  # noqa: E402

ADMIN_CODE, HEAD_CODE, AHMEDABAD_CODE = "MED01", "MED03", "MED08"
STATE = "Gujarat"
# city -> stockist names exactly as the owner wrote them
STOCKISTS: dict[str, list[str]] = {
    "AHMEDABAD": ["SHREE BRAHMANI", "ELITE HEALTHCARE", "HET MEDICAL", "SHUBHLAXMI DISTRIBUTOR", "K. CHIMANLAL",
                  "DHRUVI MEDICAL", "RM PHARMA", "BHU", "MANGLESWAR"],
    "HIMMATNAGAR": ["YUVEE ENTERPRISE"],
    "BHARUCH": ["QUICK HEALTH PHARMA"],
    "PALANPUR": ["RELIANCE MEDICAL AGENCY", "JAGDAMBA PHARMA DISTRIBUTERS"],
    "JAMNAGAR": ["SHREEJI PHARMA DISTRIBUTORS", "ARIHANT"],
    "BHAVNAGAR": ["PRARTHANA PHARMA"],
    "RAJKOT": ["MEXON WORLD", "PHARMA CENTER"],
    "JUNAGADH": ["BHARAT CHEMIST"],
    "SURAT": ["PHARMA DISTRIBUTORS", "SHREE HARI MEDICAL AGENCY"],
    "VALSAD": ["CHIRAG PHARMA AGENCY", "BHAVIN & CO."],
    "VADODARA": ["VISHAL MEDICAL STORE"],
    "GODHRA": ["AAGAM PHARMAKON"],
    "DAHOD": ["GUJARAT PHARMA"],
}
# words too common in this trade to make two names "similar"
_COMMON = set("PHARMA PHARMACEUTICALS MEDICAL MEDICALS MEDICO MEDI AGENCY AGENCIES DISTRIBUTOR DISTRIBUTORS DISTRIBUTERS "
              "DISTRIBUTORSHIP DISTRIBUTION ENTERPRISE ENTERPRISES HEALTH HEALTHCARE STORE STORES CHEMIST CHEMISTS DRUG "
              "HOUSE TRADERS LINK SHREE SHRI CO AND THE FIELD REG".split())


def assignee_code(city: str) -> str:
    return AHMEDABAD_CODE if city == "AHMEDABAD" else HEAD_CODE


def _words(name: str) -> set[str]:
    return {w for w in re.findall(r"[A-Z0-9]+", name.upper()) if len(w) > 2 and not w.isdigit()} - _COMMON


def similar(a: str, b: str) -> bool:
    return bool(_words(a) & _words(b)) or SequenceMatcher(None, norm(a), norm(b)).ratio() >= 0.85


# ------------------------------------------------------------------------------------------------ plan (read-only)
def build_plan(conn, add_missing_cities: bool = False) -> dict:
    held: list[str] = []
    users = {u["code"]: u for u in q(conn, """
        SELECT u.id, UPPER(u.registration_code) AS code, u.full_name, r.code AS role
        FROM users u JOIN roles r ON r.id = u.role_id
        WHERE u.is_active = 1 AND u.is_deleted = 0 AND u.registration_code IS NOT NULL""")}
    for code, role in ((ADMIN_CODE, "ADMIN"), (HEAD_CODE, "MANAGER"), (AHMEDABAD_CODE, "MANAGER")):
        if code not in users or users[code]["role"] != role:
            held.append(f"{code} is not an active {role}")
    if not held and not q(conn, """
            SELECT id FROM manager_mr_assignments
            WHERE manager_id = :m AND mr_id = :e AND is_active = 1 AND is_deleted = 0 AND unassigned_at IS NULL""",
                          m=users[HEAD_CODE]["id"], e=users[AHMEDABAD_CODE]["id"]):
        held.append(f"{AHMEDABAD_CODE} does not report to {HEAD_CODE}: {HEAD_CODE} would not see the Ahmedabad stockists")

    states = [s for s in q(conn, "SELECT id, name FROM states WHERE is_deleted = 0") if norm(s["name"]) == norm(STATE)]
    state_id = states[0]["id"] if len(states) == 1 else None
    if state_id is None:
        held.append(f"state {STATE} is not in the master exactly once")
    cities = q(conn, "SELECT id, name FROM cities WHERE is_deleted = 0 AND is_active = 1 AND state_id = :s", s=state_id)
    areas = q(conn, """SELECT a.id, a.name, a.city_id FROM areas a JOIN cities c ON c.id = a.city_id
                       WHERE a.is_deleted = 0 AND a.is_active = 1 AND c.state_id = :s""", s=state_id)
    area_of: dict[str, dict] = {}
    new_cities: list[str] = []
    for city in STOCKISTS:
        found = [c for c in cities if norm(c["name"]) == city]
        own = [a for a in areas if norm(a["name"]) == city and a["city_id"] in {c["id"] for c in found}]
        if len(found) == 1 and len(own) == 1:
            area_of[city] = own[0]
        elif not found and add_missing_cities:
            new_cities.append(city)
        else:
            held.append(f"city {city}: {len(found)} matching cities and {len(own)} city-level areas in the master")

    existing = q(conn, """
        SELECT s.id, s.code, s.agency_name, s.is_deleted, s.is_active, c.name AS city, u.registration_code AS holder,
               ca.employee_id
        FROM stockists s LEFT JOIN areas a ON a.id = s.area_id LEFT JOIN cities c ON c.id = a.city_id
        LEFT JOIN customer_assignments ca ON ca.stockist_id = s.id AND ca.is_active = 1
        LEFT JOIN users u ON u.id = ca.employee_id ORDER BY s.id""")
    wanted = {(norm(n), c) for c, names in STOCKISTS.items() for n in names}
    rows = []
    for city, names in STOCKISTS.items():
        for name in names:
            who = assignee_code(city)
            row = {"name": name, "city": city, "area_id": area_of.get(city, {}).get("id"), "assignee": who,
                   "stockist_id": None, "action": "CREATE + ASSIGN", "similar_deleted": []}
            same = [e for e in existing if norm(e["agency_name"]) == norm(name)]
            exact = [e for e in same if not e["is_deleted"] and norm(e["city"]) == city]
            if len(exact) == 1 and exact[0]["is_active"]:
                e = exact[0]
                row["stockist_id"] = e["id"]
                if e["employee_id"] is None:
                    row["action"] = "ASSIGN EXISTING"
                elif who in users and e["employee_id"] == users[who]["id"]:
                    row["action"] = "ALREADY DONE"
                else:
                    row["action"] = "HELD"
                    held.append(f"{name} ({city}): {e['code']} is already assigned to {e['holder'] or e['employee_id']}")
            else:
                for e in existing:
                    if (norm(e["agency_name"]), norm(e["city"])) in wanted and e not in same:
                        continue  # another stockist of this list, imported earlier
                    if e not in same and not similar(name, e["agency_name"]):
                        continue
                    label = f"{e['code']} {e['agency_name']} ({e['city'] or 'no city'})"
                    if e["is_deleted"] and e not in same:
                        row["similar_deleted"].append(label)
                    else:
                        row["action"] = "HELD"
                        held.append(f"{name} ({city}): possible duplicate of {'deleted ' if e['is_deleted'] else ''}{label}")
            if city not in area_of and city not in new_cities:
                row["action"] = "HELD"
            rows.append(row)

    creating = sum(r["action"].startswith("CREATE") for r in rows)
    codes = {e["code"] for e in existing}  # the application numbers a new stockist 1001 + number of rows
    clash = [c for c in (f"STK-{1001 + len(existing) + i}" for i in range(creating)) if c in codes]
    if clash:
        held.append(f"stockist codes already in use: {', '.join(clash)}")
    plan = {"rows": rows, "new_cities": new_cities, "state_id": state_id, "existing_total": len(existing),
            "existing_live": sum(not e["is_deleted"] for e in existing),
            "users": {c: {"id": u["id"], "name": u["full_name"]} for c, u in users.items()
                      if c in (ADMIN_CODE, HEAD_CODE, AHMEDABAD_CODE)},
            "held_for_owner": held}
    plan["plan_sha256"] = hashlib.sha256(json.dumps(plan, sort_keys=True, default=str).encode()).hexdigest()
    return plan


def render(plan: dict) -> str:
    out = [f"Stockists in the database: {plan['existing_total']} ({plan['existing_live']} live)", ""]
    for i, r in enumerate(plan["rows"], 1):
        where = f"area #{r['area_id']}" if r["area_id"] else "NEW city" if r["city"] in plan["new_cities"] else "NO CITY"
        name = plan["users"].get(r["assignee"], {}).get("name", "?")
        out.append(f"{i:>2}. {r['name']:<30} {r['city']:<12} {where:<11} -> {r['assignee']} {name:<20} {r['action']}")
        out += [f"      similar, deleted: {s}" for s in r["similar_deleted"]]
    out += ["", "Actions:   " + ", ".join(f"{k}: {n}" for k, n in Counter(r["action"] for r in plan["rows"]).items()),
            "Assignees: " + ", ".join(f"{k}: {n}" for k, n in Counter(r["assignee"] for r in plan["rows"]).items()),
            f"New cities in the master: {', '.join(plan['new_cities']) or 'none'}",
            "", "HELD FOR THE OWNER:" if plan["held_for_owner"] else "Nothing is held."]
    out += [f"  - {h}" for h in plan["held_for_owner"]]
    return "\n".join([*out, "", f"plan_sha256: {plan['plan_sha256']}", "DRY RUN: nothing was written."])


# ------------------------------------------------------------------------------------------------ write + check
def execute(db, plan: dict) -> Counter:
    """Write the plan with the application's services. ``db`` must be bound to an open outer transaction."""
    from app.modules.customers.assignment_schemas import AssignmentCreate
    from app.modules.customers.assignments import CustomerAssignmentService
    from app.modules.customers.schemas import StockistCreate
    from app.modules.customers.service import CustomerService
    from app.modules.masters.schemas import AreaCreate, CityCreate
    from app.modules.masters.service import MasterService
    from app.modules.users.models import User

    if plan["held_for_owner"]:
        raise RuntimeError("the plan still has items held for the owner")
    admin = db.get(User, plan["users"][ADMIN_CODE]["id"])
    done: Counter = Counter()
    new_area: dict[str, int] = {}
    for city in plan["new_cities"]:
        c = MasterService(db).create_city(CityCreate(state_id=plan["state_id"], name=city), user_id=admin.id)
        new_area[city] = MasterService(db).create_area(AreaCreate(city_id=c.id, name=city), user_id=admin.id).id
        done["cities"] += 1
    for r in plan["rows"]:
        if r["action"] == "ALREADY DONE":
            continue
        sid = r["stockist_id"]
        if sid is None:
            area_id = r["area_id"] or new_area[r["city"]]
            sid = CustomerService(db).create_stockist(StockistCreate(agency_name=r["name"], area_id=area_id), admin).id
            done["created"] += 1
        CustomerAssignmentService(db).assign(
            AssignmentCreate(customer_type="STOCKIST", customer_id=sid, employee_id=plan["users"][r["assignee"]]["id"]),
            admin)
        done["assigned"] += 1
    return done


def verify(db) -> list[str]:
    """Problems in the end state (empty = correct), using the application's own visibility rules."""
    from sqlalchemy import func, select

    from app.core.visibility import manager_chain_ids
    from app.modules.customers.models import Stockist
    from app.modules.customers.scope import scope_filter, scope_for_user
    from app.modules.users.models import User

    after = build_plan(db.connection())
    bad = list(after["held_for_owner"])
    bad += [f"{r['name']} ({r['city']}): still {r['action']}" for r in after["rows"] if r["action"] != "ALREADY DONE"]
    if bad:
        return bad
    ids = [r["stockist_id"] for r in after["rows"]]
    if len(set(ids)) != len(ids):
        bad.append("two list entries share one stockist")
    head, ahm = after["users"][HEAD_CODE]["id"], after["users"][AHMEDABAD_CODE]["id"]
    expected = {**dict.fromkeys([head, *manager_chain_ids(db, head)], len(ids)), ahm: len(STOCKISTS["AHMEDABAD"])}
    for user in db.query(User).filter(User.is_active == True, User.is_deleted == False):  # noqa: E712
        clause = scope_filter(Stockist, scope_for_user(db, user))
        query = select(func.count(Stockist.id)).where(Stockist.id.in_(ids))
        seen = db.scalar(query if clause is None else query.where(clause))
        want = len(ids) if clause is None else expected.get(user.id, 0)
        if seen != want:
            bad.append(f"{user.registration_code or user.id} sees {seen} of the {len(ids)} stockists, expected {want}")
    return bad


def apply_plan(engine, plan: dict) -> tuple[Counter, list[str]]:
    """Everything in one transaction. The services commit internally: here that only ends a savepoint."""
    from sqlalchemy.orm import Session

    with engine.connect() as conn, conn.begin() as outer:
        with Session(bind=conn, autoflush=False, join_transaction_mode="create_savepoint") as db:
            done = execute(db, plan)
            bad = verify(db)
        if bad:
            outer.rollback()
    return done, bad


def read_plan(engine, add_missing_cities: bool) -> dict:
    with engine.connect() as conn:
        try:
            return build_plan(conn, add_missing_cities)
        finally:
            conn.rollback()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--add-missing-cities", action="store_true", help="add a city that the master lacks (city + area)")
    ap.add_argument("--apply", action="store_true", help="write the plan (needs --plan-hash and --backup-dir)")
    ap.add_argument("--plan-hash", help="plan_sha256 of the dry run the owner approved")
    ap.add_argument("--backup-dir", help="folder ON THE SQL SERVER MACHINE for the verified backup")
    a = ap.parse_args()

    from app.db.session import engine

    plan = read_plan(engine, a.add_missing_cities)
    if not a.apply:
        print(f"Database: {engine.url.database}")
        print(render(plan))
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
    print("backup:", backup_database(engine.url, a.backup_dir, "gujarat_stockists"))
    if read_plan(engine, a.add_missing_cities)["plan_sha256"] != a.plan_hash:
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
