"""Real client employee migration. DRY-RUN BY DEFAULT; the first run never writes anything.

    python scripts/import_employees.py "<ExportXLS_users (1).xlsx>" --active-xlsx "<ExportXLS_users.xlsx>"
    python scripts/import_employees.py ... --apply --plan-hash <sha256> --backup-dir <folder on the SQL Server machine>

What the plan does (nothing here is run by a dry run)
* MED01 (the permanent Admin) is never touched.
* The employees in the active-only workbook become ACTIVE users (login enabled).
* Every other row is a FORMER employee: kept as an inactive, login-disabled user + profile with its resignation
  date, shown under Employee Records. They can never sign in (inactive + sign-in disabled).
* Existing active demo/test users are soft-deactivated (tokens revoked, history untouched, never deleted) and
  their Registration Codes are released ONLY if they hold no blocking dependency (active customer assignments).
* Role: the workbook has none. Every imported account gets --default-role (MR, the least-privileged role; the
  column is NOT NULL) and is flagged for review. An optional --role-map CSV (reg_code,role) overrides it later;
  roles stay editable in Employee Master. Managers are never assumed.
* Names are whitespace-cleaned. State/District/City are normalised ONLY through verified rules (exact match to the
  seeded masters, a short list of unambiguous State spellings, or an owner-approved district alias); anything else
  keeps the original text and is reported.
* Designation / reporting line / territory: read from seed/data/client_employees/hierarchy_proposed.csv (the workbook
  has none, so every row is PROPOSED and flagged `designation_status=PROPOSED`). Role follows designation
  (MD..ARBH -> MANAGER, MR -> MR). Territory = the employee's own City matched EXACTLY to an existing Territory
  Master (or "<CITY> HQ"); nothing is created or guessed, unresolved people are listed.
* A demo user holding customers has them reassigned (history kept) to the validated employee named in
  seed/data/client_employees/customer_reassignment.csv; demo mappings/manager links are closed, never deleted.
* An email clash with a demo user is resolved by deriving <code>@mediate.com for the NEW employee; the two are
  never merged unless the identity is verified (they are reported side by side).
* RE-RUN SAFETY: this is a ONE-TIME cutover. If any employee was already imported (audit rows
  EMPLOYEE_MIGRATION_IMPORTED, or a workbook Reg.Code already held by a user with the same mobile) the plan marks
  them SKIP_ALREADY_IMPORTED, never touches or deactivates them, and --apply REFUSES (exit 7). There is no override:
  to bring another machine to the same data, restore a backup (see project-docs/EMPLOYEE_SETUP.md).
  Verify with: python scripts/verify_employees.py
* --apply refuses unless --plan-hash equals the plan recomputed from the CURRENT database, takes a verified
  SQL Server backup first (COPY_ONLY, CHECKSUM, RESTORE VERIFYONLY) and writes in ONE transaction.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import ntpath
import re
import secrets
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.employee_audit import code_of, digits, load_sheet, mask, norm  # noqa: E402

OUT = ROOT / "reports" / "real_employee_migration"
SRC = ROOT / "seed" / "data" / "client_geo"
EMP = ROOT / "seed" / "data" / "client_employees"
ADMIN_CODE = "MED01"
IMPORT_AUDIT = "EMPLOYEE_MIGRATION_IMPORTED"
SKIP_ACTION = "SKIP_ALREADY_IMPORTED"
ALL_INDIA = "ALL INDIA"
# Unambiguous State spelling fixes (spelling/rename only). Applied only if the result exists in the states master.
STATE_FIXES = {"ORISSA": "ODISHA", "UTTARPRADESH": "UTTAR PRADESH", "CHHATTISGARGH": "CHHATTISGARH", "CHHATISHGARDH": "CHHATTISGARH"}
SAMPLE_BLANK = ("pan_no", "uan_no", "esic_no", "driving_license", "alt_phone", "contact_person_name", "aadhar_no",
                "bank_account_no", "bank_beneficiary_name", "bank_branch")
FLOATS = {"hq_allowance": "HQ Allowance", "ex_allowance": "Ex Allowance", "os_allowance": "OS Allowance", "salary": "Salary",
          "mobile_exp": "Mobile Exp.", "internet_exp": "Internet Exp.", "per_km_rate": "Per KM."}
TEXT = {"pan_no": "PAN Number", "uan_no": "UAN Number", "esic_no": "ESIC Number", "driving_license": "Driving Licence Number",
        "alt_phone": "Alternative Mobile Number", "contact_person_name": "Contact Person Name", "dob": "D.O.B",
        "aadhar_no": "Aadhar No.", "doj": "D.O.J", "address_line1": "Add1", "address_line2": "Add2", "address_line3": "Add3",
        "pincode": "PinCode", "area_name": "Area", "state_code": "StateCode", "bank_account_no": "A/C No.",
        "bank_beneficiary_name": "Name1", "bank_branch": "Branch Name"}


def clean(v) -> str:
    return re.sub(r"\s+", " ", str(v if v is not None else "").replace("\t", " ")).strip()


def read_masters(db):
    from sqlalchemy import text
    states = {norm(n): n for (n,) in db.execute(text("select name from states where is_deleted=0"))}
    sid = {norm(n): i for i, n in db.execute(text("select id, name from states where is_deleted=0"))}
    cities: dict[int, dict[str, str]] = {}
    for s_id, n in db.execute(text("select state_id, name from cities where is_deleted=0")):
        cities.setdefault(s_id, {})[norm(n)] = n
    districts = {norm(n): n for (n,) in db.execute(text("select name from master_items where type='DISTRICT' and is_deleted=0"))}
    return states, sid, cities, districts


def approved_aliases():
    out, p = {}, SRC / "district_alias_proposed.csv"
    if p.exists():
        for r in csv.DictReader(open(p, encoding="utf-8")):
            if r["approved"].strip().upper() == "YES":
                out[norm(r["client_district"])] = norm(r["proposed_lgd_district"])
    return out


def build_row(r, col, masters, aliases, role, role_map):
    states, sid, cities, districts = masters
    g = lambda h: r[col[h]]  # noqa: E731
    code, _ = code_of(g("Reg.Code"))
    prof: dict = {k: (clean(g(h)) or None) for k, h in TEXT.items()}
    for k, h in FLOATS.items():
        prof[k] = float(g(h) or 0)
    prof["delay_days"] = int(g("Delay Days") or 0)
    changes = []
    # location (text columns only; no master IDs are stored on a profile)
    st_raw = clean(g("State")).rstrip(". ")
    st_key = STATE_FIXES.get(norm(st_raw), norm(st_raw))
    if st_key in states:
        prof["state"] = states[st_key]
        if clean(g("State")) != states[st_key]:
            changes.append(f"state '{clean(g('State'))}' -> '{states[st_key]}'")
    else:
        prof["state"] = clean(g("State")) or None
        changes.append("state UNRESOLVED (kept original)")
    d_key = norm(g("District"))
    d_key = d_key if d_key in districts else aliases.get(d_key, d_key)
    if d_key in districts:
        prof["district"] = districts[d_key]
        if clean(g("District")) != districts[d_key]:
            changes.append(f"district '{clean(g('District'))}' -> '{districts[d_key]}'")
    else:
        prof["district"] = clean(g("District")) or None
        changes.append("district UNRESOLVED (kept original)")
    c_key = norm(g("City"))
    s_id = sid.get(st_key)
    if s_id and c_key in cities.get(s_id, {}):
        prof["city"] = cities[s_id][c_key]
    else:
        prof["city"] = clean(g("City")) or None
        changes.append("city UNRESOLVED (kept original)")
    sample = (clean(g("PAN Number")).upper() == "ABCDE1234F") or clean(g("Aadhar No.")).startswith("4589")
    if sample:
        for k in SAMPLE_BLANK:
            prof[k] = None
        changes.append("sample-looking identity/bank values NOT imported (verify with owner)")
    resg = g("RESG. DATE")
    resg_s = resg.date().isoformat() if isinstance(resg, datetime) else (clean(resg) or None)
    user = {"reg_code": code, "full_name": clean(g("Name")), "phone": digits(g("Mob. No.")),
            "email": (clean(g("Email Address")).lower() or f"{code.lower()}@mediate.com"),
            "role_code": role_map.get(code, role)}
    return user, prof, resg_s, changes



def load_hierarchy() -> dict:
    p = EMP / "hierarchy_proposed.csv"
    return {r["reg_code"].strip().upper(): r for r in csv.DictReader(open(p, encoding="utf-8"))} if p.exists() else {}


def load_reassignments() -> list[dict]:
    p = EMP / "customer_reassignment.csv"
    return list(csv.DictReader(open(p, encoding="utf-8"))) if p.exists() else []


def hierarchy_problems(rows: dict, active_codes: set[str]) -> list[str]:
    """Validate the proposed designation/reporting rows: coverage, nine designations, strict seniority, no cycles."""
    from app.modules.hierarchy.ranks import DESIGNATION_RANK, SUPPORTED_DESIGNATIONS
    problems: list[str] = []
    if set(rows) != active_codes:
        problems.append(f"hierarchy file covers {len(rows)} codes; workbook has {len(active_codes)} (diff: {sorted(set(rows) ^ active_codes)})")
    for c, r in rows.items():
        d = r["designation"].strip().upper()
        if d not in SUPPORTED_DESIGNATIONS:
            problems.append(f"{c}: unsupported designation {d}")
        if c == ADMIN_CODE:
            if d != "ADMIN" or r["reports_to"].strip():
                problems.append("MED01 must be ADMIN with no manager")
            continue
        if d == "ADMIN":
            problems.append(f"{c}: only MED01 may be ADMIN")
        b = r["reports_to"].strip().upper()
        if d == "MD":
            if b:
                problems.append(f"{c}: MD cannot report to anyone")
            continue
        if not b or b not in rows:
            problems.append(f"{c}: reporting manager '{b}' missing")
            continue
        bd = rows[b]["designation"].strip().upper()
        if bd not in DESIGNATION_RANK or d not in DESIGNATION_RANK or DESIGNATION_RANK[bd] >= DESIGNATION_RANK[d]:
            problems.append(f"{c} ({d}) reports to {b} ({bd}): manager must be strictly more senior")
    for c in rows:  # cycle check (cannot happen with strict ranks, verified anyway)
        seen, cur = set(), c
        while cur and cur in rows:
            if cur in seen:
                problems.append(f"{c}: circular reporting line")
                break
            seen.add(cur)
            cur = rows[cur]["reports_to"].strip().upper()
    return problems


def read_territories(db):
    from sqlalchemy import text
    byname: dict[str, list[tuple[int, str]]] = {}
    for i, n, code in db.execute(text("select id, name, code from territory_masters where is_deleted=0 and is_active=1")):
        byname.setdefault(norm(n), []).append((i, code))
    return byname


def resolve_territory(h, byname, state_terr):
    """(territory_name, id, how) using exact normalised matches only; designation RBH may sit on the State territory."""
    d, city, area, state = h["designation"].strip().upper(), norm(h["city"]), norm(h["area"]), norm(h["state"])
    tries = []
    if d in ("MD", "DIRECTOR"):
        tries.append((ALL_INDIA, "company-wide designation -> ALL INDIA"))
    if d == "RBH" and state in state_terr:
        tries.append((state, "RBH covers the State territory"))
    for cand, how in ((city, "city exact"), (f"{city} HQ", "city + HQ exact"), (area, "Area column exact")):
        tries.append((cand, how))
    for name, how in tries:
        hit = byname.get(norm(name), [])
        if len(hit) == 1:
            return norm(name), hit[0][0], how
        if len(hit) > 1:
            return None, None, f"AMBIGUOUS ({len(hit)} territories named {name})"
    return None, None, "UNRESOLVED (no exact territory master)"


def build_plan(db, xlsx, active_xlsx, role="MR", role_map=None, hierarchy=None, reassign_rows=None):
    """``hierarchy`` = validated rows from load_hierarchy (None = legacy flat import, used by unit tests)."""
    from sqlalchemy import text
    role_map = dict(role_map or {})
    if hierarchy:
        from app.modules.hierarchy.ranks import DESIGNATION_ROLE
        for c, h in hierarchy.items():
            if c != ADMIN_CODE:
                role_map.setdefault(c, DESIGNATION_ROLE[h["designation"].strip().upper()])
    header, data, _ = load_sheet(xlsx)
    _, act, _ = load_sheet(active_xlsx)
    col = {h: i for i, h in enumerate(header)}
    active_codes = {code_of(r[col["Reg.Code"]])[0] for r in act}
    masters, aliases = read_masters(db), approved_aliases()
    users = {r.id: dict(r._mapping) for r in db.execute(text(
        "select u.id, u.registration_code code, u.full_name, u.phone, u.email, u.is_active, r.code role_code "
        "from users u join roles r on r.id=u.role_id where u.is_deleted=0"))}
    admin = next((u for u in users.values() if u["code"] == ADMIN_CODE and u["role_code"] == "ADMIN"), None)
    if not admin:
        raise SystemExit(f"{ADMIN_CODE} Admin not found - refusing to plan.")
    by_code = {u["code"]: u for u in users.values() if u["code"]}
    emails = {u["email"].lower() for u in users.values() if u["email"]}
    email_owner = {u["email"].lower(): u for u in users.values() if u["email"]}
    # employees a previous run already created: never demo users, never touched again
    imported_ids = {int(i) for (i,) in db.execute(text("select entity_id from audit_logs where action=:a and entity_type='users'"),
                                                  {"a": IMPORT_AUDIT}) if str(i).isdigit()}
    demo_ids = {u["id"] for u in users.values() if u["role_code"] != "ADMIN" and u["code"] != ADMIN_CODE and u["is_active"]
                and u["id"] not in imported_ids}
    phones = {digits(u["phone"])[-10:]: u["id"] for u in users.values() if u["phone"]}

    entries, seen_mobile = [], set()
    for r in data:
        user, prof, resg, changes = build_row(r, col, masters, aliases, role, role_map)
        code = user["reg_code"]
        action, blockers, entry_extra = "", [], {}
        existing = by_code.get(code)
        if code == ADMIN_CODE:
            action = "KEEP_ADMIN_UNTOUCHED"
        elif existing and (existing["id"] in imported_ids or (
                digits(existing["phone"])[-10:] and digits(existing["phone"])[-10:] == digits(user["phone"])[-10:])):
            action = SKIP_ACTION  # same code + same person (or imported by an earlier run): already there
        elif not re.fullmatch(r"[6-9]\d{9}", user["phone"][-10:] if user["phone"] else ""):
            action, blockers = "HOLD", ["invalid mobile"]
        elif user["phone"][-10:] in seen_mobile:
            action, blockers = "HOLD", ["duplicate mobile inside workbook"]
        else:
            user["phone"] = user["phone"][-10:]
            seen_mobile.add(user["phone"])
            is_active_emp = code in active_codes
            action = "CREATE_ACTIVE_EMPLOYEE" if is_active_emp else "CREATE_FORMER_EMPLOYEE_RECORD"
            if existing and existing["phone"] and digits(existing["phone"])[-10:] != user["phone"]:
                # the code is held by a demo user: released by the demo step below
                pass
            owner = phones.get(user["phone"])
            if owner is not None and (existing is None or owner != existing["id"]):
                blockers.append(f"mobile already used by user {owner}")
            if user["email"] in emails:
                holder = email_owner.get(user["email"])
                derived = f"{code.lower()}@mediate.com"
                if holder and holder["id"] in demo_ids and derived not in emails:
                    first = lambda n: (norm(n).split() or [""])[0]  # noqa: E731
                    identity = {"other_user_id": holder["id"], "other_reg_code": holder["code"], "other_name": holder["full_name"],
                                "same_email": True, "same_first_name": first(holder["full_name"]) == first(user["full_name"]),
                                "same_mobile": digits(holder["phone"])[-10:] == user["phone"],
                                "verdict": "NOT VERIFIED AS THE SAME PERSON - kept as two separate people; no merge"}
                    entry_extra["identity_check"] = identity
                    entry_extra["email_resolution"] = f"workbook email already used by demo user {holder['id']}; new account uses the derived email {derived}; the demo user keeps its email"
                    user["email"] = derived
                else:
                    blockers.append("email already exists")
            if existing and not existing["is_active"] and existing["id"] not in imported_ids:
                blockers.append("registration code held by an inactive user (needs manual review)")
            if blockers:
                action = "HOLD"
        payload = {"user": user, "profile": prof, "resignation_date": resg}
        entries.append({"reg_code": code, "action": action, "blockers": blockers, "role": user["role_code"] if action.startswith("CREATE") else "",
                        "active": code in active_codes, "resignation_date": resg, "location_changes": changes,
                        "name": user["full_name"], "mobile_masked": mask(user["phone"], 4), **entry_extra, "payload_sha256":
                        hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest(), "_payload": payload})


    # designation / reporting line / territory (PROPOSED - the workbook has none)
    hier_plan, terr_summary, problems = [], Counter(), []
    if hierarchy:
        from app.modules.hierarchy.ranks import DESIGNATION_ROLE
        problems = hierarchy_problems(hierarchy, active_codes)
        byname = read_territories(db)
        state_terr = {norm(n) for n in byname if n in {"GUJARAT", "ODISHA", "UTTAR PRADESH", "CHHATTISGARH", "MAHARASHTRA", "JHARKHAND"}}
        desig_ids = {norm(n): i for i, n in db.execute(text("select id, name from designations where is_deleted=0 and is_active=1"))}
        all_india = byname.get(norm(ALL_INDIA), [])
        if len(all_india) != 1:
            problems.append("territory master 'ALL INDIA' must exist exactly once")
        for e in entries:
            c = e["reg_code"]
            if c == ADMIN_CODE or not e["action"].startswith("CREATE") or not e["active"]:
                continue
            h = hierarchy[c]
            d = h["designation"].strip().upper()
            tname, tid, how = resolve_territory(h, byname, state_terr)
            # parent: the State territory when it exists, else ALL INDIA (never a made-up parent)
            parent = None
            if tid is not None and norm(tname) != norm(ALL_INDIA):
                st = norm(h["state"])
                st_hit = byname.get(st, [])
                if norm(tname) == st or len(st_hit) != 1:
                    parent = all_india[0][0] if len(all_india) == 1 else None
                else:
                    parent = st_hit[0][0]
            if d not in desig_ids:
                problems.append(f"{c}: designation {d} is not an active designation master")
            terr_summary[("MAPPED" if tid else "UNRESOLVED")] += 1
            row = {"reg_code": c, "name": e["name"], "designation": d, "designation_id": desig_ids.get(d), "role": DESIGNATION_ROLE[d],
                   "reports_to": h["reports_to"].strip().upper() or None, "state": h["state"], "city": h["city"],
                   "territory": tname, "territory_id": tid, "territory_basis": how, "parent_territory_id": parent,
                   "status": "PROPOSED - needs review"}
            e["designation"], e["reports_to"], e["territory"], e["territory_basis"] = d, row["reports_to"], tname, how
            hier_plan.append(row)
            if tid is None:
                problems.append(f"{c}: territory {how}")
        missing = [e["reg_code"] for e in entries if e["active"] and e["action"] == "HOLD"]
        if missing:
            problems.append(f"active employees on HOLD, not represented: {missing}")

    # demo / test users: every active non-admin user (none of them are in the client workbook as the same person)
    keep_codes = {e["reg_code"] for e in entries if e["action"] in ("KEEP_ADMIN_UNTOUCHED", SKIP_ACTION)}
    demo = []
    for u in sorted(users.values(), key=lambda x: x["id"]):
        if u["role_code"] == "ADMIN" or u["code"] in keep_codes or not u["is_active"] or u["id"] in imported_ids:
            continue
        a = db.execute(text("select count(*) from customer_assignments where employee_id=:i and is_active=1"), {"i": u["id"]}).scalar()
        m = db.execute(text("select count(*) from manager_mr_assignments where (manager_id=:i or mr_id=:i) and unassigned_at is null and is_deleted=0"), {"i": u["id"]}).scalar()
        hist = sum(db.execute(text(q), {"i": u["id"]}).scalar() for q in (
            "select count(*) from attendances where user_id=:i", "select count(*) from dcr_visits where user_id=:i",
            "select count(*) from approval_requests where requester_id=:i", "select count(*) from audit_logs where user_id=:i"))
        demo.append({"user_id": u["id"], "reg_code": u["code"], "name": u["full_name"], "role": u["role_code"],
                     "action": "DEACTIVATE_AND_RELEASE_CODE" if u["code"] else "DEACTIVATE",
                     "history_rows_kept": hist, "active_customer_assignments": a, "active_manager_mr_links": m,
                     "active_territory_mappings": db.execute(text("select count(*) from employee_territory_mappings where employee_id=:i and is_active=1"), {"i": u["id"]}).scalar(),
                     "blocked": bool(a), "reassign_to": None, "customers": []})
    # customers held by a demo user are moved (history kept) to a validated, active, imported MR/Manager
    targets = {e["reg_code"]: e for e in entries if e["action"] == "CREATE_ACTIVE_EMPLOYEE" and e["role"] in ("MR", "MANAGER")}
    rmap = {r["from_user_reg_code"].strip().upper(): r for r in (reassign_rows or [])}
    for d in demo:
        if not d["active_customer_assignments"]:
            continue
        d["customers"] = [{"assignment_id": r.id, "type": r.customer_type, "customer_id": r.doctor_id or r.chemist_id or r.stockist_id}
                          for r in db.execute(text("select id, customer_type, doctor_id, chemist_id, stockist_id from customer_assignments where employee_id=:i and is_active=1 order by id"), {"i": d["user_id"]})]
        r = rmap.get((d["reg_code"] or "").upper())
        if r and r["to_reg_code"].strip().upper() in targets:
            d["reassign_to"], d["blocked"] = r["to_reg_code"].strip().upper(), False
            d["reassign_basis"] = r["basis"]
    plan = {"admin_kept": {"user_id": admin["id"], "reg_code": ADMIN_CODE},
            "default_role": role, "employees": [{k: v for k, v in e.items() if k != "_payload"} for e in entries],
            "demo_users": demo, "hierarchy": hier_plan, "hierarchy_problems": problems,
            "designation_distribution": dict(Counter(r["designation"] for r in hier_plan) | ({"ADMIN": 1} if hierarchy else {})),
            "territory_summary": dict(terr_summary)}
    plan_hash = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    return plan, plan_hash, entries, admin


def prior_import_problems(db, entries) -> list[str]:
    """Reasons this database must NOT be imported into again (empty list = first import, safe to proceed)."""
    from sqlalchemy import text
    problems = []
    n = db.execute(text("select count(*) from audit_logs where action=:a"), {"a": IMPORT_AUDIT}).scalar()
    if n:
        problems.append(f"{n} employees were already imported into this database ({IMPORT_AUDIT} audit rows)")
    skipped = [e["reg_code"] for e in entries if e["action"] == SKIP_ACTION]
    if skipped:
        problems.append(f"{len(skipped)} workbook employees already exist with the same code and mobile: {skipped[:10]}")
    return problems


def execute(db, entries, plan, admin_id):
    """Write the plan on this session (flush only). The caller commits or rolls back."""
    again = prior_import_problems(db, entries)
    if again:
        raise RuntimeError("refusing a repeated import: " + "; ".join(again))
    from app.core.security import hash_password
    from app.modules.auth.models import RefreshToken
    from app.modules.common.models import AuditLog
    from app.modules.customers.assignments import CustomerAssignmentService
    from app.modules.customers.models import CustomerAssignment
    from app.modules.hierarchy.models import EmployeeTerritoryMapping
    from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User

    now = datetime.now(UTC)

    def audit(uid, action, details):
        db.add(AuditLog(user_id=admin_id, action=action, entity_type="users", entity_id=str(uid), details=str(details)))

    for d in plan["demo_users"]:
        if d["blocked"]:
            raise RuntimeError(f"user {d['user_id']} still holds active customer assignments with no valid reassignment target")
        u = db.get(User, d["user_id"])
        u.is_active = False
        u.updated_by = admin_id
        for t in db.query(RefreshToken).filter(RefreshToken.user_id == u.id, RefreshToken.is_revoked == False):  # noqa: E712
            t.is_revoked = True
        if u.employee_profile:
            u.employee_profile.login_enabled = False
        for m in db.query(EmployeeTerritoryMapping).filter(EmployeeTerritoryMapping.employee_id == u.id, EmployeeTerritoryMapping.is_active == True):  # noqa: E712
            m.is_active, m.unassigned_at, m.updated_by = False, now, admin_id  # history row kept
        for lk in db.query(ManagerMRAssignment).filter(
            (ManagerMRAssignment.mr_id == u.id) | (ManagerMRAssignment.manager_id == u.id), ManagerMRAssignment.unassigned_at.is_(None)
        ):
            lk.is_active, lk.unassigned_at, lk.updated_by = False, now, admin_id
        released = u.registration_code
        u.registration_code = None  # released for the real employee; history is keyed by user id, not by code
        audit(u.id, "EMPLOYEE_MIGRATION_DEACTIVATED", {"released_code": released})
    db.flush()
    created: dict[str, int] = {}
    roles = {r.code: r.id for r in db.query(Role).all()}
    for e in entries:
        if not e["action"].startswith("CREATE"):
            continue
        p = e["_payload"]
        active = e["action"] == "CREATE_ACTIVE_EMPLOYEE"
        u = User(email=p["user"]["email"], full_name=p["user"]["full_name"], phone=p["user"]["phone"], role_id=roles[p["user"]["role_code"]],
                 hashed_password=hash_password(secrets.token_urlsafe(32)), is_active=active, force_password_change=False, created_by=admin_id)
        u.registration_code = p["user"]["reg_code"]
        db.add(u)
        db.flush()
        proposed = active and e["reg_code"] in {h["reg_code"] for h in plan.get("hierarchy", [])}
        prof = EmployeeProfile(user_id=u.id, login_enabled=active, resignation_date=None if active else p["resignation_date"],
                               designation_status="PROPOSED" if proposed else None, **p["profile"])
        db.add(prof)
        audit(u.id, "EMPLOYEE_MIGRATION_IMPORTED", {"code": u.registration_code, "active": active})
        created[u.registration_code] = u.id
    db.flush()
    # reporting lines + territory mappings (PROPOSED). Admin keeps MED01 untouched, so MED01 is never in this list.
    for h in plan.get("hierarchy", []):
        uid = created[h["reg_code"]]
        boss = created.get(h["reports_to"]) if h["reports_to"] else None
        if h["reports_to"] and boss is None:
            raise RuntimeError(f"{h['reg_code']}: reporting manager {h['reports_to']} was not created")
        if h["territory_id"] is None or h["designation_id"] is None:
            raise RuntimeError(f"{h['reg_code']}: territory/designation unresolved; refusing to write a partial hierarchy")
        db.add(EmployeeTerritoryMapping(employee_id=uid, territory_id=h["territory_id"], parent_territory_id=h["parent_territory_id"],
                                        manager_id=boss, designation_id=h["designation_id"], assigned_at=now, is_active=True,
                                        created_by=admin_id, updated_by=admin_id))
        if boss:
            db.add(ManagerMRAssignment(manager_id=boss, mr_id=uid, assigned_at=now, created_by=admin_id, updated_by=admin_id))
        audit(uid, "EMPLOYEE_HIERARCHY_PROPOSED", {"designation": h["designation"], "reports_to": h["reports_to"], "territory": h["territory"]})
    db.flush()
    # customers of a demo user move to the validated employee (old row closed, new row opened: history kept)
    for d in plan["demo_users"]:
        if not d.get("reassign_to"):
            continue
        target = db.get(User, created[d["reassign_to"]])
        if target is None or not target.is_active or target.role.code not in ("MR", "MANAGER"):
            raise RuntimeError(f"reassignment target {d['reassign_to']} is not an active MR/Manager")
        for c in d["customers"]:
            row = db.get(CustomerAssignment, c["assignment_id"])
            if row is None or not row.is_active or row.employee_id != d["user_id"]:
                raise RuntimeError(f"assignment {c['assignment_id']} changed since the plan; refusing")
            fk = {"DOCTOR": "doctor_id", "CHEMIST": "chemist_id", "STOCKIST": "stockist_id"}[row.customer_type]
            cid = getattr(row, fk)
            row.is_active, row.unassigned_at, row.unassigned_by, row.updated_by = False, now, admin_id, admin_id
            row.notes = ((row.notes or "") + " | closed by employee migration")[:500]
            db.flush()  # the old active row must be closed before the new one is inserted (filtered unique index)
            db.add(CustomerAssignmentService._new_row(row.customer_type, cid, target.id, admin_id, "ADMIN", now,
                                                      f"Reassigned from demo user {d['reg_code']} by employee migration"))
            audit(target.id, "EMPLOYEE_MIGRATION_CUSTOMER_REASSIGNED", {"from": d["user_id"], "type": row.customer_type, "customer_id": cid})
    db.flush()
    for d in plan["demo_users"]:
        left = db.query(CustomerAssignment).filter(CustomerAssignment.employee_id == d["user_id"], CustomerAssignment.is_active == True).count()  # noqa: E712
        if left:
            raise RuntimeError(f"demo user {d['user_id']} still holds {left} active customer assignments")


def backup_database(url, directory: str) -> str:
    """COPY_ONLY, CHECKSUM backup + RESTORE VERIFYONLY (SQL Server). Raises on any failure."""
    from sqlalchemy import create_engine
    if url.get_backend_name() != "mssql":
        raise RuntimeError("backup is only automated for SQL Server")
    path = ntpath.join(directory, f"{url.database}_pre_employee_migration_{datetime.now():%Y%m%d_%H%M%S}.bak")
    eng = create_engine(url, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        for sql in (f"BACKUP DATABASE [{url.database}] TO DISK = N'{path}' WITH COPY_ONLY, CHECKSUM, INIT",
                    f"RESTORE VERIFYONLY FROM DISK = N'{path}' WITH CHECKSUM"):
            cur = c.connection.cursor()
            cur.execute(sql)
            while cur.nextset():  # the statement only finishes once every informational result set is consumed
                pass
            cur.close()
    return path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("--active-xlsx", required=True)
    ap.add_argument("--default-role", default="MR", choices=["MR", "MANAGER"])
    ap.add_argument("--role-map")
    ap.add_argument("--no-hierarchy", dest="hierarchy", action="store_false", help="legacy flat import (no designations)")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan-hash")
    ap.add_argument("--backup-dir")
    a = ap.parse_args()
    role_map = {}
    if a.role_map:
        role_map = {norm(r["reg_code"]): r["role"].strip().upper() for r in csv.DictReader(open(a.role_map, encoding="utf-8"))}

    from app.db.session import SessionLocal, engine
    db = SessionLocal()
    try:
        hier = load_hierarchy() if a.hierarchy else None
        plan, h, entries, admin = build_plan(db, a.xlsx, a.active_xlsx, a.default_role, role_map, hierarchy=hier,
                                             reassign_rows=load_reassignments())
        db.rollback()
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "final_migration_plan.json").write_text(json.dumps({**plan, "plan_sha256": h, "db": {"dialect": engine.url.get_backend_name(), "host": engine.url.host, "database": engine.url.database},
                                                                  "status": "DRY RUN - nothing executed"}, indent=1), encoding="utf-8")
        c = Counter(e["action"] for e in entries)
        print(json.dumps({"plan_sha256": h, "employees": dict(c), "demo_users": Counter(d["action"] for d in plan["demo_users"]),
                          "demo_blocked": [d["user_id"] for d in plan["demo_users"] if d["blocked"]],
                          "designations": plan["designation_distribution"], "territories": plan["territory_summary"],
                          "hierarchy_problems": plan["hierarchy_problems"],
                          "held": [(e["reg_code"], e["blockers"]) for e in entries if e["action"] == "HOLD"],
                          "default_role": a.default_role, "previously_imported": prior_import_problems(db, entries)}, indent=1, default=str))
        if not a.apply:
            print("DRY RUN - nothing was written.")
            return 0
        again = prior_import_problems(db, entries)
        if again:
            print("REFUSING: employees were already imported here; nothing was changed.", *again, sep="\n  - ")
            print("To get the same data on another database restore a backup; see project-docs/EMPLOYEE_SETUP.md.")
            return 7
        if a.plan_hash != h:
            print("REFUSING: --plan-hash does not match the plan recomputed from the current database.")
            return 2
        if plan.get("hierarchy_problems"):
            print("REFUSING: hierarchy problems:", plan["hierarchy_problems"])
            return 5
        if any(d["blocked"] for d in plan["demo_users"]):
            print("REFUSING: some demo users still hold active customer assignments.")
            return 3
        from sqlalchemy import inspect as sa_inspect
        have = {c["name"] for c in sa_inspect(db.get_bind()).get_columns("employee_profiles")}
        if not {"resignation_date", "designation_status"} <= have:
            print("REFUSING: run `alembic upgrade head` first (employee_profiles needs resignation_date + designation_status).")
            return 6
        if not a.backup_dir:
            print("REFUSING: --backup-dir is required (a verified backup is taken first).")
            return 4
        print("backup:", backup_database(engine.url, a.backup_dir))
        execute(db, entries, plan, admin["id"])
        db.commit()
        print("APPLIED in one transaction.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
