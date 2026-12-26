"""Client employee + reporting-hierarchy cutover (2026-12-24). Dry run by default; writes only with --apply.

    python scripts/client_hierarchy_cutover.py                      # dry run: prints the plan and its plan_sha256
    python scripts/client_hierarchy_cutover.py --json > plan.json
    python scripts/client_hierarchy_cutover.py --apply --plan-hash <approved sha256> --backup-dir "D:\\Backups"
    python scripts/client_hierarchy_cutover.py --verify             # read-only end-state check, any time

--apply refuses unless: the source files have no problems, nothing is held for the owner, and the plan recomputed
from the live database has exactly the approved hash (before AND after the backup). It then takes a COPY_ONLY
backup verified with RESTORE VERIFYONLY, writes everything in ONE transaction, re-runs every end-state check inside
that transaction and commits only if all pass (otherwise rolls back: nothing written).

Sources (owner-supplied, authoritative):
* seed/data/client_employees/client_hierarchy_2026-12-24.csv  code, name, designation, reports_to, HQ (no mobiles)
* ../import-data/client_employees_2026-12-24.csv              code, name, mobile (outside Git: personal data)

What the plan does (owner decisions D1-D8 of project-docs/CLIENT_HIERARCHY_CUTOVER_PLAN.md):
* the 49 source employees become the ONLY active field employees: matched by Registration Code, created when absent;
* designation ZBH/RBH/ARBH -> MANAGER role, BH -> MR role (decision D5);
* the seeded test accounts ("Test Manager NN" / "Test MR NN") are soft-deactivated: login off, code released,
  sessions revoked, their links/mappings/assignments closed. Rows and history are kept, nothing is deleted;
* active employees that are not in the source are deactivated (--others deactivate) or left alone (--others hold);
* manager_mr_assignments and employee_territory_mappings are rebuilt from the HTML: identical rows are kept,
  every other active row is CLOSED (is_active=0 + unassigned_at), never deleted, and the new rows are opened;
* every active employee_area_assignments row is closed (history kept); Area/State/City/Territory masters untouched;
* every active customer_assignments row is closed; demo chemists/stockists/hospitals are soft-deleted (rows kept);
  the doctor master imported on 2026-12-23 is kept unless --doctors reset.

The dry run and --verify send only SELECT statements (each is checked) and roll back. Mobile numbers are compared
in full but printed as the last 4 digits only.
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
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HIERARCHY_CSV = ROOT / "seed" / "data" / "client_employees" / "client_hierarchy_2026-12-24.csv"
PRIVATE_CSV = ROOT.parent / "import-data" / "client_employees_2026-12-24.csv"
ADMIN_CODE = "MED01"
ROLE_OF = {"ZBH": "MANAGER", "RBH": "MANAGER", "ARBH": "MANAGER", "BH": "MR"}
TEST_NAME = re.compile(r"^TEST (MANAGER|MR) \d+$", re.I)
# State territory each chart view hangs under (only used for people who get a NEW territory mapping)
STATE_OF_VIEW = {"Odisha": "ODISHA", "Odisha/Chhattisgarh": "ODISHA", "Chhattisgarh": "CHHATTISGARH",
                 "Gujarat": "GUJARAT", "Maharashtra": "MAHARASHTRA", "Uttar Pradesh": "UTTAR PRADESH",
                 "Uttar Pradesh/Jharkhand": "UTTAR PRADESH", "Jharkhand": "JHARKHAND"}
_READ_ONLY = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def q(conn, sql: str, **params) -> list[dict]:
    from sqlalchemy import text
    if not _READ_ONLY.match(sql) or ";" in sql.strip().rstrip(";"):
        raise RuntimeError(f"dry run is read-only; refused statement: {sql[:60]}")
    return [dict(r._mapping) for r in conn.execute(text(sql), params)]


def norm(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def city(s) -> str:
    """Territory name -> bare city key ('BERHAMPUR HQ.', 'BERHAMPUR ' -> 'BERHAMPUR')."""
    return re.sub(r"HQ$", "", norm(s))


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))[-10:]


def mask(s) -> str:
    d = digits(s)
    return f"…{d[-4:]}" if d else "-"


# ------------------------------------------------------------------------------------------------ sources
def load_sources() -> tuple[list[dict], list[str]]:
    problems: list[str] = []
    with HIERARCHY_CSV.open(encoding="utf-8") as f:
        rows = [dict(r) for r in csv.DictReader(f)]
    with PRIVATE_CSV.open(encoding="utf-8") as f:
        mobiles = {r["reg_code"].strip().upper(): r for r in csv.DictReader(f)}
    for r in rows:
        r["reg_code"] = r["reg_code"].strip().upper()
        r["reports_to"] = (r["reports_to"] or "").strip().upper() or None
        p = mobiles.get(r["reg_code"])
        if p is None:
            problems.append(f"{r['reg_code']}: no mobile in the private file")
        elif norm(p["name"]) != norm(r["name"]):
            problems.append(f"{r['reg_code']}: name differs between the two source files")
        r["mobile"] = digits(p["mobile"]) if p else ""
        if len(r["mobile"]) != 10:
            problems.append(f"{r['reg_code']}: mobile is not 10 digits")
        if r["designation"] not in ROLE_OF:
            problems.append(f"{r['reg_code']}: unknown designation {r['designation']}")
    codes = [r["reg_code"] for r in rows]
    by = {r["reg_code"]: r for r in rows}
    problems += [f"duplicate code {c}" for c, n in Counter(codes).items() if n > 1]
    problems += [f"duplicate mobile {mask(m)}" for m, n in Counter(r["mobile"] for r in rows).items() if n > 1]
    for r in rows:
        if r["reports_to"] and r["reports_to"] not in by:
            problems.append(f"{r['reg_code']}: manager {r['reports_to']} is not in the source")
        if r["designation"] == "BH" and not r["reports_to"]:
            problems.append(f"{r['reg_code']}: a BH must report to someone")
        seen, cur = set(), r["reg_code"]
        while cur:
            if cur in seen:
                problems.append(f"{r['reg_code']}: circular reporting line")
                break
            seen.add(cur)
            cur = by[cur]["reports_to"] if cur in by else None
        boss = by.get(r["reports_to"] or "")
        if boss and ROLE_OF.get(boss["designation"]) != "MANAGER":
            problems.append(f"{r['reg_code']}: reports to {boss['reg_code']} who is a {boss['designation']} (not a manager)")
    return rows, problems


# ------------------------------------------------------------------------------------------------ plan
def build_plan(conn, src: list[dict], src_problems: list[str], aliases: dict[str, str], others: str, doctors: str) -> dict:
    users = q(conn, """
        SELECT u.id, u.registration_code AS code, u.full_name, u.phone, u.email, r.code AS role,
               u.is_active, u.is_deleted, p.login_enabled, p.designation_status
        FROM users u JOIN roles r ON r.id = u.role_id LEFT JOIN employee_profiles p ON p.user_id = u.id""")
    by_id = {u["id"]: u for u in users}
    by_code = {u["code"].upper(): u for u in users if u["code"]}
    des = {d["name"].upper(): d["id"] for d in q(conn, "SELECT id, name FROM designations WHERE is_deleted = 0")}
    terrs = q(conn, "SELECT id, code, name FROM territory_masters WHERE is_deleted = 0 AND is_active = 1")
    t_by_id = {t["id"]: t for t in terrs}
    links = q(conn, """SELECT id, manager_id, mr_id FROM manager_mr_assignments
                       WHERE is_active = 1 AND is_deleted = 0 AND unassigned_at IS NULL""")
    maps = q(conn, """SELECT id, employee_id, territory_id, parent_territory_id, manager_id, designation_id
                      FROM employee_territory_mappings WHERE is_active = 1""")
    map_of = {m["employee_id"]: m for m in maps}
    tokens = {r["user_id"]: r["n"] for r in q(conn, "SELECT user_id, COUNT(*) n FROM refresh_tokens WHERE is_revoked = 0 GROUP BY user_id")}
    areas = q(conn, "SELECT id, employee_id, area_id FROM employee_area_assignments WHERE is_active = 1")
    cust = q(conn, """SELECT id, employee_id, customer_type FROM customer_assignments
                      WHERE is_active = 1 AND unassigned_at IS NULL""")

    def code(uid):
        u = by_id.get(uid)
        return (u["code"] or f"id{uid}") if u else f"id{uid}"

    held: list[str] = []
    # ---------------------------------------------------------------- 1. identity of every source employee
    ident: dict[str, dict] = {}
    test_ids = {u["id"] for u in users if TEST_NAME.match(u["full_name"] or "") and u["role"] != "ADMIN"}
    for r in src:
        c, mob = r["reg_code"], r["mobile"]
        holder = by_code.get(aliases.get(c, c))
        same_mobile = [u for u in users if digits(u["phone"]) == mob and not u["is_deleted"]]
        if holder and holder["id"] not in test_ids and holder["is_active"] and not holder["is_deleted"]:
            ok_name, ok_mob = norm(holder["full_name"]) == norm(r["name"]), digits(holder["phone"]) == mob
            if not ok_mob:
                held.append(f"{c}: DB mobile {mask(holder['phone'])} differs from source {mask(mob)}; confirm which is right")
            ident[c] = {"action": "UPDATE" if aliases.get(c, c) == c else "UPDATE_VIA_ALIAS", "user_id": holder["id"],
                        "db_code": holder["code"], "name_change": None if ok_name else [holder["full_name"], r["name"]],
                        "mobile_ok": ok_mob}
        elif holder and holder["id"] in test_ids:
            ident[c] = {"action": "CREATE", "releases_code_from": f"{holder['code']} ({holder['full_name']})"}
        elif holder:  # inactive / deleted real person holds the code
            other = [u for u in same_mobile if u["is_active"]]
            held.append(
                f"{c}: code belongs to inactive '{holder['full_name']}'; the source mobile is on "
                + (", ".join(f"{u['code']} '{u['full_name']}'" for u in other) or "nobody")
                + f". Confirm the code (pass --code-alias {c}=<db code> to keep the existing account)")
            ident[c] = {"action": "HOLD"}
        else:
            ident[c] = {"action": "CREATE"}
        if ident[c]["action"] == "HOLD":
            # whoever already carries this person's mobile is NOT retired while the code question is open
            ident[c]["protect_ids"] = [u["id"] for u in same_mobile if u["is_active"]]
        if ident[c]["action"] == "CREATE":
            clash = [u for u in same_mobile if u["is_active"] and u["id"] not in test_ids]
            if clash:
                held.append(f"{c}: source mobile already on active {[u['code'] for u in clash]}")
            email = f"{c.lower()}@mediate.com"
            owner = next((u for u in users if (u["email"] or "").lower() == email), None)
            ident[c]["email"] = email
            if owner is not None and owner["id"] in test_ids:
                ident[c]["frees_email_from"] = owner["code"]  # retired test account gets retired-test-<code>@mediate.invalid
            elif owner is not None:
                ident[c]["email"] = None
                held.append(f"{c}: e-mail {email} already used by {owner['code']}; an alternative must be agreed")
    uid_of = {c: i.get("user_id") for c, i in ident.items()}
    src_user_ids = {v for v in uid_of.values() if v}
    protected_ids = {p for i in ident.values() for p in i.get("protect_ids", [])}

    # ---------------------------------------------------------------- 2. accounts to retire
    admin_id = by_code[ADMIN_CODE]["id"]
    active = [u for u in users if u["is_active"] and not u["is_deleted"] and u["id"] != admin_id]
    test_retire = sorted((u for u in active if u["id"] in test_ids), key=lambda u: u["code"] or "")
    other_active = sorted((u for u in active if u["id"] not in test_ids and u["id"] not in src_user_ids
                           and u["id"] not in protected_ids), key=lambda u: u["code"] or "")
    protected = sorted((u for u in active if u["id"] in protected_ids), key=lambda u: u["code"] or "")

    def retire_row(u, kind):
        return {"code": u["code"], "name": u["full_name"], "role": u["role"], "kind": kind,
                "release_code": kind == "TEST_ACCOUNT", "live_sessions_to_revoke": tokens.get(u["id"], 0),
                "email_after": f"retired-test-{(u['code'] or str(u['id'])).lower()}@mediate.invalid"
                if kind == "TEST_ACCOUNT" else u["email"],
                "manager_links_to_close": sum(1 for ln in links if u["id"] in (ln["manager_id"], ln["mr_id"])),
                "mappings_to_close": 1 if u["id"] in map_of else 0,
                "area_assignments_to_close": sum(1 for a in areas if a["employee_id"] == u["id"]),
                "customer_assignments_to_close": sum(1 for a in cust if a["employee_id"] == u["id"])}

    # ---------------------------------------------------------------- 3. designations / roles
    missing_des = sorted({r["designation"] for r in src} - set(des))
    role_changes, profile_changes = [], []
    for r in src:
        uid = uid_of.get(r["reg_code"])
        want = ROLE_OF[r["designation"]]
        if uid and by_id[uid]["role"] != want:
            role_changes.append(f"{r['reg_code']} {r['name']}: {by_id[uid]['role']} -> {want} ({r['designation']})")
        if uid and (by_id[uid]["login_enabled"] is not True and by_id[uid]["login_enabled"] != 1):
            profile_changes.append(f"{r['reg_code']}: login_enabled -> true")

    # ---------------------------------------------------------------- 4. reporting links
    want_links = {(r["reports_to"], r["reg_code"]) for r in src if r["reports_to"]}
    have_links = {}
    for ln in links:
        have_links[(code(ln["manager_id"]), code(ln["mr_id"]))] = ln
    keep_links = sorted(k for k in want_links if k in have_links and uid_of.get(k[0]) and uid_of.get(k[1])
                        and have_links[k]["manager_id"] == uid_of[k[0]] and have_links[k]["mr_id"] == uid_of[k[1]])
    open_links = sorted(want_links - set(keep_links))
    close_links = sorted(f"{m} -> {e}" for (m, e) in have_links if (m, e) not in set(keep_links))

    # ---------------------------------------------------------------- 5. territory mappings
    used_terr: dict[str, set[int]] = defaultdict(set)   # city key -> territory ids already used by source people
    parent_of_terr: dict[int, int | None] = {}
    for m in maps:
        parent_of_terr.setdefault(m["territory_id"], m["parent_territory_id"])
        if m["employee_id"] in src_user_ids:
            used_terr[city(t_by_id.get(m["territory_id"], {}).get("name"))].add(m["territory_id"])
    state_terr = {norm(t["name"]): t["id"] for t in terrs}
    keep_maps, open_maps, close_maps = [], [], []
    for r in src:
        c = r["reg_code"]
        uid = uid_of.get(c)
        cur = map_of.get(uid) if uid else None
        hq = city(r["hq"])
        if cur and city(t_by_id.get(cur["territory_id"], {}).get("name")) == hq:
            terr, parent, how = cur["territory_id"], cur["parent_territory_id"], "current territory already = HQ"
        else:
            cands = sorted(used_terr.get(hq, set()))
            if not cands:  # the plain master name ("RAIPUR", not "RAIPUR." / "RAIPUR HQ") first
                cands = [t["id"] for t in terrs if (t["name"] or "").strip().upper() == r["hq"].strip().upper()]
            if not cands:
                cands = [t["id"] for t in terrs if norm(t["name"]) == hq]
            if len(cands) != 1:
                held.append(f"{c}: HQ '{r['hq']}' has {len(cands)} candidate territories "
                            f"{[t_by_id[i]['name'] for i in cands][:6]}; pick one")
                terr, parent, how = None, None, "UNRESOLVED"
            else:
                terr = cands[0]
                parent = parent_of_terr.get(terr) or state_terr.get(STATE_OF_VIEW.get(r["state_view"], "")) \
                    or state_terr.get("ALLINDIA")
                how = "territory already used for this HQ" if hq in used_terr else "exact Territory Master name"
        mgr = uid_of.get(r["reports_to"]) if r["reports_to"] else None
        want = {"territory": t_by_id[terr]["name"].strip() if terr else None,
                "parent": t_by_id[parent]["name"].strip() if parent in t_by_id else None,
                "designation": r["designation"], "manager": r["reports_to"], "how": how}
        same = (cur is not None and terr is not None and cur["territory_id"] == terr
                and cur["parent_territory_id"] == parent and cur["manager_id"] == mgr
                and cur["designation_id"] == des.get(r["designation"]))
        if same:
            keep_maps.append(c)
        else:
            if cur:
                close_maps.append(c)
            open_maps.append({"code": c, **want})
    for m in maps:
        if m["employee_id"] not in src_user_ids:
            close_maps.append(code(m["employee_id"]))

    # ---------------------------------------------------------------- 6. customers / areas
    cust_counts = {t: q(conn, f"SELECT COUNT(*) n FROM {t} WHERE is_deleted = 0")[0]["n"]
                   for t in ("doctors", "chemists", "stockists", "hospitals")}
    with_history = {t: q(conn, f"""SELECT COUNT(*) n FROM {t} c WHERE c.is_deleted = 0 AND (
                        EXISTS (SELECT 1 FROM dcr_visits v WHERE v.{col} = c.id)
                        OR EXISTS (SELECT 1 FROM follow_ups f WHERE f.{col} = c.id))""")[0]["n"]
                    for t, col in (("doctors", "doctor_id"), ("chemists", "chemist_id"),
                                   ("stockists", "stockist_id"), ("hospitals", "hospital_id"))}
    soft_delete = {t: cust_counts[t] for t in ("chemists", "stockists", "hospitals")}
    if doctors == "reset":
        soft_delete["doctors"] = cust_counts["doctors"]

    # ---------------------------------------------------------------- 7. open workflow touched by the change
    workflow = {
        "pending_tour_approvals_by_requester": [
            f"{r['code']}: {r['n']}" for r in q(conn, """SELECT u.registration_code code, COUNT(*) n FROM approval_requests a
                JOIN users u ON u.id = a.requester_id WHERE a.status = 'PENDING' GROUP BY u.registration_code""")],
        "open_tour_plans": [f"{r['e']} {r['status']} {r['y']}-{r['m']:02d} reviewer={r['rv']}" for r in q(conn, """
            SELECT e.registration_code e, p.status, p.plan_year y, p.plan_month m, rv.registration_code rv
            FROM tp_monthly_plans p JOIN users e ON e.id = p.employee_id LEFT JOIN users rv ON rv.id = p.reviewer_manager_id
            WHERE p.is_deleted = 0 AND p.status IN ('DRAFT', 'SUBMITTED')""")],
        "pending_area_requests": [f"{r['e']} -> manager {r['m']}" for r in q(conn, """
            SELECT e.registration_code e, m.registration_code m FROM tp_area_requests a
            JOIN users e ON e.id = a.employee_id LEFT JOIN users m ON m.id = a.manager_id
            WHERE a.is_deleted = 0 AND a.status = 'PENDING'""")],
        "open_tasks": [f"{r['a']} (from {r['b']})" for r in q(conn, """
            SELECT a.registration_code a, b.registration_code b FROM tasks t JOIN users a ON a.id = t.assigned_to_id
            JOIN users b ON b.id = t.created_by_id WHERE t.status IN ('ASSIGNED', 'IN_PROGRESS', 'SUBMITTED')""")],
    }

    # ---------------------------------------------------------------- 8. expected end state + checks
    by_role = Counter(ROLE_OF[r["designation"]] for r in src)
    held_codes = sorted(c for c, i in ident.items() if i["action"] == "HOLD")
    kept_others = 0 if others == "deactivate" else len(other_active)
    plan = {
        "sources": {"hierarchy_csv": HIERARCHY_CSV.name, "private_csv": PRIVATE_CSV.name, "employees": len(src),
                    "by_designation": dict(Counter(r["designation"] for r in src)), "problems": src_problems},
        "options": {"code_aliases": aliases, "others": others, "doctors": doctors},
        "held_for_owner": held,
        "employees": {
            "update": sorted(f"{c} (user {i['user_id']}{', DB code ' + i['db_code'] if i['action'] == 'UPDATE_VIA_ALIAS' else ''})"
                             + (f" rename {i['name_change'][0]!r} -> {i['name_change'][1]!r}" if i.get("name_change") else "")
                             for c, i in ident.items() if i["action"].startswith("UPDATE")),
            "create": sorted(f"{c} {next(r['name'] for r in src if r['reg_code'] == c)} [{next(r['designation'] for r in src if r['reg_code'] == c)}]"
                             f" email={i.get('email')}" + (f"; first releases code from {i['releases_code_from']}" if i.get("releases_code_from") else "")
                             + (f"; e-mail freed from retired {i['frees_email_from']}" if i.get("frees_email_from") else "")
                             for c, i in ident.items() if i["action"] == "CREATE"),
            "hold": held_codes,
            "role_changes": role_changes,
            "profile_changes": profile_changes,
            "designations_to_add_to_master": missing_des,
        },
        "retire_test_accounts": [retire_row(u, "TEST_ACCOUNT") for u in test_retire],
        "active_not_in_source": [dict(retire_row(u, "REAL_NOT_IN_SOURCE"), action=others.upper()) for u in other_active],
        "protected_pending_code_decision": [f"{u['code']} {u['full_name']}" for u in protected],
        "manager_links": {"active_now": len(links), "keep": len(keep_links), "close": close_links,
                          "open": [f"{m} -> {e}" for m, e in open_links]},
        "territory_mappings": {"active_now": len(maps), "keep": keep_maps, "close": sorted(set(close_maps)),
                               "open": open_maps},
        "area_assignments_to_close": [f"{code(a['employee_id'])}: area {a['area_id']}" for a in areas],
        "customer_assignments_to_close": dict(Counter(f"{code(a['employee_id'])} {a['customer_type']}" for a in cust)),
        "customer_master": {"live_now": cust_counts, "live_with_visit_or_followup_history": with_history,
                            "soft_delete": soft_delete, "doctors": doctors.upper()},
        "workflow_affected": workflow,
        "expected_after_apply": {
            "active_users": 1 + len(src) - len(held_codes) + kept_others,
            "active_managers": by_role["MANAGER"], "active_mrs": by_role["MR"] + (kept_others if others == "hold" else 0),
            "active_manager_links": len(want_links), "active_territory_mappings": len(src),
            "active_area_assignments": 0, "active_customer_assignments": 0,
            "live_doctors": cust_counts["doctors"] if doctors == "keep" else 0,
            "live_chemists": 0, "live_stockists": 0, "live_hospitals": 0,
        },
        "post_apply_checks": [
            "every source code -> exactly one active user with that code, source name and source mobile",
            "every active non-admin user is in the source (unless --others hold)",
            "each source employee has exactly one open manager link equal to the HTML (top 4 have none)",
            "no employee has two open manager links; walking up from anyone never loops",
            "role = MANAGER for ZBH/RBH/ARBH, MR for BH; one active territory mapping each with that designation",
            "0 open area assignments, 0 open customer assignments; masters (state/district/city/area/territory) unchanged",
            "test accounts: is_active=0, login disabled, no code, no live refresh token",
            "row counts of attendances, dcr_visits, follow_ups, tasks, tp_* and audit_logs unchanged (no history lost)",
        ],
    }
    # ---------------------------------------------------------------- 9. machine-readable operations (part of the hash)
    kept_map_ids = {map_of[uid_of[c]]["id"] for c in keep_maps}
    kept_link_ids = {have_links[k]["id"] for k in keep_links}
    role_changed_ids = sorted(uid_of[r["reg_code"]] for r in src
                              if uid_of.get(r["reg_code"]) and by_id[uid_of[r["reg_code"]]]["role"] != ROLE_OF[r["designation"]])
    retire_ops = [{"user_id": u["id"], "code": u["code"], "kind": "TEST_ACCOUNT",
                   "email_after": f"retired-test-{(u['code'] or str(u['id'])).lower()}@mediate.invalid"} for u in test_retire]
    if others == "deactivate":
        retire_ops += [{"user_id": u["id"], "code": u["code"], "kind": "REAL_NOT_IN_SOURCE", "email_after": None}
                       for u in other_active]
    plan["ops"] = {
        "admin_id": admin_id,
        "designations_to_add": missing_des,
        "retire": retire_ops,
        "create": [{"code": c, "email": i["email"]} for c, i in sorted(ident.items()) if i["action"] == "CREATE"],
        "update": [{"code": c, "user_id": i["user_id"]} for c, i in sorted(ident.items()) if i["action"].startswith("UPDATE")],
        "revoke_sessions_of_role_changed": role_changed_ids,
        "close_link_ids": sorted(ln["id"] for ln in links if ln["id"] not in kept_link_ids),
        "open_links": [list(k) for k in open_links],
        "close_mapping_ids": sorted(m["id"] for m in maps if m["id"] not in kept_map_ids),
        "keep_mapping_ids": sorted(kept_map_ids),
        "open_mappings": [{"code": o["code"], "designation": o["designation"], "manager": o["manager"],
                           "territory_id": next((t["id"] for t in terrs if t["name"].strip() == o["territory"]), None)
                           if o["territory"] else None,
                           "parent_territory_id": next((t["id"] for t in terrs if t["name"].strip() == o["parent"]), None)
                           if o["parent"] else None} for o in open_maps],
        "close_area_ids": sorted(a["id"] for a in areas),
        "close_customer_assignment_ids": sorted(a["id"] for a in cust),
        "soft_delete": {t: sorted(r["id"] for r in q(conn, f"SELECT id FROM {t} WHERE is_deleted = 0")) for t in soft_delete},
        "history_rows": history_counts(conn),
    }
    # the territory chosen for a new mapping must be the exact row the plan shows (names are unique after strip?)
    for o, op in zip(open_maps, plan["ops"]["open_mappings"], strict=True):
        if o["territory"] and sum(t["name"].strip() == o["territory"] for t in terrs) != 1:
            held.append(f"{o['code']}: territory name '{o['territory']}' is not unique in the master")
        if op["territory_id"] is None:
            held.append(f"{o['code']}: no territory resolved")
    blob = json.dumps(plan, sort_keys=True, default=str).encode()
    plan["plan_sha256"] = hashlib.sha256(blob).hexdigest()
    return plan


HISTORY_TABLES = ("attendances", "dcr_visits", "dcr_visit_photos", "follow_ups", "tasks", "task_history", "leave_requests",
                  "approval_requests", "tp_monthly_plans", "tp_plan_entries", "tp_entry_areas", "route_deviations",
                  "record_reviews", "meetings", "doctors", "chemists", "stockists", "hospitals", "users",
                  "employee_profiles")


def history_counts(conn) -> dict[str, int]:
    """Row counts that the cutover must never lower (it closes or flags rows; it never deletes)."""
    return {t: q(conn, f"SELECT COUNT(*) n FROM {t}")[0]["n"] for t in HISTORY_TABLES}


# ------------------------------------------------------------------------------------------------ apply
def execute(db, plan: dict, src: list[dict]) -> dict[str, int]:
    """Write the plan on this session (flush only; the caller commits or rolls back). Returns counts."""
    from app.core.security import hash_password
    from app.modules.auth.models import RefreshToken
    from app.modules.common.models import AuditLog
    from app.modules.customers.models import Chemist, CustomerAssignment, Doctor, Hospital, Stockist
    from app.modules.employee_areas.models import EmployeeAreaAssignment
    from app.modules.hierarchy.models import EmployeeTerritoryMapping as Mapping
    from app.modules.masters.models import Designation
    from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User

    ops, now = plan["ops"], datetime.now(UTC)
    admin_id = ops["admin_id"]
    by_src = {r["reg_code"]: r for r in src}
    roles = {r.code: r.id for r in db.query(Role).all()}
    done: Counter = Counter()

    def audit(action: str, entity_id, summary: str, details: dict | None = None) -> None:
        db.add(AuditLog(user_id=admin_id, module="EMPLOYEES", channel="SCRIPT", action=action, entity_type="users",
                        entity_id=str(entity_id), summary=summary[:500],
                        details=json.dumps(details, default=str) if details else None))

    def revoke(uid: int) -> int:
        n = 0
        for t in db.query(RefreshToken).filter(RefreshToken.user_id == uid, RefreshToken.is_revoked == False):  # noqa: E712
            t.is_revoked, n = True, n + 1
        return n

    # 1. designation master
    for name in ops["designations_to_add"]:
        if db.query(Designation).filter(Designation.name == name).first() is None:
            db.add(Designation(code=name, name=name, description={"ZBH": "Zonal Business Head"}.get(name),
                               sort_order=10, is_active=True, created_by=admin_id, updated_by=admin_id))
            audit("CLIENT_CUTOVER_DESIGNATION_ADDED", name, f"Designation {name} added to the master")
    db.flush()
    des = {d.name.upper(): d.id for d in db.query(Designation).filter(Designation.is_deleted == False)}  # noqa: E712

    # 2. retire test accounts / employees not in the source (codes + e-mails released first)
    for r in ops["retire"]:
        u = db.get(User, r["user_id"])
        if u is None or not u.is_active or (u.registration_code or None) != (r["code"] or None):
            raise RuntimeError(f"user {r['user_id']} changed since the plan; refusing")
        u.is_active, u.updated_by = False, admin_id
        if u.employee_profile is not None:
            u.employee_profile.login_enabled = False
        sessions = revoke(u.id)
        before = {"code": u.registration_code, "email": u.email}
        if r["kind"] == "TEST_ACCOUNT":
            u.registration_code = None
            u.email = r["email_after"]
        audit("CLIENT_CUTOVER_RETIRED_TEST" if r["kind"] == "TEST_ACCOUNT" else "CLIENT_CUTOVER_DEACTIVATED", u.id,
              f"{r['kind']}: {before['code']} {u.full_name} deactivated", {"before": before, "sessions_revoked": sessions})
        done["retired"] += 1
    db.flush()

    # 3. close old links / mappings / area + customer assignments (history rows kept)
    for lid in ops["close_link_ids"]:
        ln = db.get(ManagerMRAssignment, lid)
        if ln is None or ln.unassigned_at is not None:
            raise RuntimeError(f"manager link {lid} changed since the plan; refusing")
        ln.is_active, ln.unassigned_at, ln.updated_by = False, now, admin_id
    prior_flags: dict[int, dict] = {}
    for mid in ops["close_mapping_ids"]:
        m = db.get(Mapping, mid)
        if m is None or not m.is_active:
            raise RuntimeError(f"territory mapping {mid} changed since the plan; refusing")
        prior_flags[m.employee_id] = {"location_enabled": m.location_enabled, "is_live_trackable": m.is_live_trackable,
                                      "geofence_enabled": m.geofence_enabled, "ref_code": m.ref_code,
                                      "ref_territory_id": m.ref_territory_id, "effective_from": m.effective_from}
        m.is_active, m.unassigned_at, m.updated_by = False, now, admin_id
    for aid in ops["close_area_ids"]:
        a = db.get(EmployeeAreaAssignment, aid)
        if a is None or not a.is_active:
            raise RuntimeError(f"area assignment {aid} changed since the plan; refusing")
        a.is_active, a.unassigned_at, a.unassigned_by, a.updated_by = False, now, admin_id, admin_id
        a.notes = ((a.notes or "") + " | closed by client hierarchy cutover 2026-12-24").strip(" |")[:500]
    for cid in ops["close_customer_assignment_ids"]:
        ca = db.get(CustomerAssignment, cid)
        if ca is None or not ca.is_active or ca.unassigned_at is not None:
            raise RuntimeError(f"customer assignment {cid} changed since the plan; refusing")
        ca.is_active, ca.unassigned_at, ca.unassigned_by, ca.updated_by = False, now, admin_id, admin_id
        ca.notes = ((ca.notes or "") + " | closed by client hierarchy cutover 2026-12-24").strip(" |")[:500]
    audit("CLIENT_CUTOVER_ASSIGNMENTS_CLOSED", "batch", "Old reporting links, mappings, area and customer assignments closed",
          {"links": ops["close_link_ids"], "mappings": ops["close_mapping_ids"], "areas": ops["close_area_ids"],
           "customer_assignments": ops["close_customer_assignment_ids"]})
    db.flush()

    # 4. create the employees that are not in the database yet
    uid: dict[str, int] = {o["code"]: o["user_id"] for o in ops["update"]}
    for c in ops["create"]:
        r = by_src[c["code"]]
        if db.query(User).filter(User.registration_code == c["code"]).first() is not None:
            raise RuntimeError(f"{c['code']} is still held by another account; refusing")
        u = User(email=c["email"], full_name=r["name"], phone=r["mobile"], role_id=roles[ROLE_OF[r["designation"]]],
                 hashed_password=hash_password(secrets.token_urlsafe(32)), is_active=True,
                 force_password_change=False, created_by=admin_id, updated_by=admin_id)
        u.registration_code = c["code"]
        db.add(u)
        db.flush()
        db.add(EmployeeProfile(user_id=u.id, login_enabled=True, designation_status="VERIFIED"))
        uid[c["code"]] = u.id
        audit("CLIENT_CUTOVER_CREATED", u.id, f"{c['code']} {r['name']} created as {r['designation']}",
              {"code": c["code"], "designation": r["designation"]})
        done["created"] += 1
    db.flush()

    # 5. update the employees that already exist (role per designation, sign-in on, placement verified)
    role_changed = set(ops["revoke_sessions_of_role_changed"])
    for o in ops["update"]:
        r, u = by_src[o["code"]], db.get(User, o["user_id"])
        if u is None or not u.is_active or u.is_deleted:
            raise RuntimeError(f"{o['code']}: user {o['user_id']} is no longer active; refusing")
        before = {"role": u.role.code if u.role else None, "name": u.full_name}
        u.role_id, u.updated_by = roles[ROLE_OF[r["designation"]]], admin_id
        if norm(u.full_name) != norm(r["name"]):
            u.full_name = r["name"]
        prof = u.employee_profile
        if prof is None:
            prof = EmployeeProfile(user_id=u.id, login_enabled=True)
            db.add(prof)
        prof.login_enabled, prof.designation_status = True, "VERIFIED"
        sessions = revoke(u.id) if u.id in role_changed else 0
        audit("CLIENT_CUTOVER_UPDATED", u.id, f"{o['code']} placed as {r['designation']} under {r['reports_to'] or 'Admin'}",
              {"before": before, "role": ROLE_OF[r["designation"]], "sessions_revoked": sessions})
        done["updated"] += 1
    db.flush()

    # 6. open the new reporting links and territory mappings
    for mgr_code, member_code in ops["open_links"]:
        db.add(ManagerMRAssignment(manager_id=uid[mgr_code], mr_id=uid[member_code], assigned_at=now,
                                   created_by=admin_id, updated_by=admin_id))
        done["links_opened"] += 1
    db.flush()
    for m in ops["open_mappings"]:
        emp = uid[m["code"]]
        flags = prior_flags.get(emp, {})
        db.add(Mapping(employee_id=emp, territory_id=m["territory_id"], parent_territory_id=m["parent_territory_id"],
                       manager_id=uid[m["manager"]] if m["manager"] else None, designation_id=des[m["designation"]],
                       assigned_at=now, is_active=True, created_by=admin_id, updated_by=admin_id, **flags))
        done["mappings_opened"] += 1
    db.flush()

    # 7. soft-delete the demo customer masters (rows kept, so visit history still shows the name)
    models = {"chemists": Chemist, "stockists": Stockist, "hospitals": Hospital, "doctors": Doctor}
    for table, ids in ops["soft_delete"].items():
        model = models[table]
        for i in range(0, len(ids), 500):
            n = (db.query(model).filter(model.id.in_(ids[i:i + 500]), model.is_deleted == False)  # noqa: E712
                 .update({model.is_deleted: True, model.is_active: False, model.updated_by: admin_id,
                          model.updated_at: now}, synchronize_session=False))
            done[f"{table}_soft_deleted"] += n
        if done[f"{table}_soft_deleted"] != len(ids):
            raise RuntimeError(f"{table}: expected {len(ids)} rows to soft-delete, got {done[f'{table}_soft_deleted']}")
        audit("CLIENT_CUTOVER_CUSTOMERS_RESET", table, f"{len(ids)} demo {table} soft-deleted", {"ids": ids})
    db.flush()
    return dict(done)


# ------------------------------------------------------------------------------------------------ verify
def verify(conn, src: list[dict], plan: dict | None = None) -> list[str]:
    """Read-only checks of the end state. Returns the failures (empty = all good)."""
    bad: list[str] = []
    users = q(conn, """SELECT u.id, u.registration_code code, u.full_name, u.phone, r.code role, u.is_active,
                              u.is_deleted, p.login_enabled, p.designation_status
                       FROM users u JOIN roles r ON r.id = u.role_id LEFT JOIN employee_profiles p ON p.user_id = u.id""")
    by_code: dict[str, list[dict]] = defaultdict(list)
    for u in users:
        if u["code"]:
            by_code[u["code"].upper()].append(u)
    code_of = {u["id"]: (u["code"] or f"id{u['id']}") for u in users}
    uid: dict[str, int] = {}
    for r in src:
        live = [u for u in by_code.get(r["reg_code"], []) if u["is_active"] and not u["is_deleted"]]
        if len(live) != 1:
            bad.append(f"{r['reg_code']}: {len(live)} active users with this code")
            continue
        u = live[0]
        uid[r["reg_code"]] = u["id"]
        if norm(u["full_name"]) != norm(r["name"]):
            bad.append(f"{r['reg_code']}: name differs from the source")
        if digits(u["phone"]) != r["mobile"]:
            bad.append(f"{r['reg_code']}: mobile differs from the source")
        if u["role"] != ROLE_OF[r["designation"]]:
            bad.append(f"{r['reg_code']}: role {u['role']} but {r['designation']} needs {ROLE_OF[r['designation']]}")
        if not u["login_enabled"]:
            bad.append(f"{r['reg_code']}: sign-in disabled")
    src_ids = set(uid.values())
    extra = [u["code"] for u in users if u["is_active"] and not u["is_deleted"] and u["role"] not in ("ADMIN", "ERP ADMIN")
             and u["id"] not in src_ids]
    if extra:
        bad.append(f"active non-admin users not in the source: {extra}")
    links = q(conn, """SELECT manager_id, mr_id FROM manager_mr_assignments
                       WHERE is_active = 1 AND is_deleted = 0 AND unassigned_at IS NULL""")
    have = Counter((code_of.get(ln["manager_id"]), code_of.get(ln["mr_id"])) for ln in links)
    want = Counter((r["reports_to"], r["reg_code"]) for r in src if r["reports_to"])
    if have != want:
        bad.append(f"reporting links differ from the chart: missing {sorted(set(want) - set(have))}, "
                   f"unexpected {sorted(set(have) - set(want))}, duplicated {[k for k, n in have.items() if n > 1]}")
    maps = q(conn, """SELECT m.employee_id, m.manager_id, d.name des FROM employee_territory_mappings m
                      LEFT JOIN designations d ON d.id = m.designation_id WHERE m.is_active = 1""")
    by_emp: dict[int, list[dict]] = defaultdict(list)
    for m in maps:
        by_emp[m["employee_id"]].append(m)
    for r in src:
        ms = by_emp.get(uid.get(r["reg_code"], -1), [])
        boss = uid.get(r["reports_to"]) if r["reports_to"] else None
        if len(ms) != 1 or (ms[0]["des"] or "").upper() != r["designation"] or ms[0]["manager_id"] != boss:
            bad.append(f"{r['reg_code']}: territory mapping does not match the chart")
    stray = [code_of.get(e) for e in by_emp if e not in src_ids]
    if stray:
        bad.append(f"active territory mappings for people outside the source: {stray}")
    for sql, label in (("SELECT COUNT(*) n FROM employee_area_assignments WHERE is_active = 1", "open area assignments"),
                       ("SELECT COUNT(*) n FROM customer_assignments WHERE is_active = 1 AND unassigned_at IS NULL",
                        "open customer assignments")):
        n = q(conn, sql)[0]["n"]
        if n:
            bad.append(f"{n} {label} remain")
    leaked = q(conn, """SELECT u.id FROM users u WHERE u.is_active = 0 AND u.full_name LIKE 'Test %'
                        AND (u.registration_code IS NOT NULL
                             OR EXISTS (SELECT 1 FROM refresh_tokens t WHERE t.user_id = u.id AND t.is_revoked = 0))""")
    if leaked:
        bad.append(f"{len(leaked)} retired test accounts still hold a code or a live session")
    if plan is not None:
        ops = plan["ops"]
        for table in ops["soft_delete"]:
            n = q(conn, f"SELECT COUNT(*) n FROM {table} WHERE is_deleted = 0")[0]["n"]
            if n:
                bad.append(f"{table}: {n} live rows remain")
        now_counts = history_counts(conn)
        for t, n in ops["history_rows"].items():
            if t == "users":
                if now_counts[t] != n + len(ops["create"]):
                    bad.append(f"{t}: {now_counts[t]} rows, expected {n + len(ops['create'])}")
            elif t == "employee_profiles":
                if now_counts[t] < n + len(ops["create"]):
                    bad.append(f"{t}: {now_counts[t]} rows, expected at least {n + len(ops['create'])}")
            elif now_counts[t] != n:
                bad.append(f"{t}: row count changed {n} -> {now_counts[t]} (history must not change)")
    return bad


def render(p: dict) -> str:
    out = []
    w = out.append
    w("== SOURCES")
    w(f"  {p['sources']}")
    w(f"== OPTIONS {p['options']}")
    w(f"== HELD FOR OWNER ({len(p['held_for_owner'])})")
    out.extend("  ! " + h for h in p["held_for_owner"])
    e = p["employees"]
    w(f"== EMPLOYEES  update={len(e['update'])} create={len(e['create'])} hold={e['hold']}")
    w("  create:")
    out.extend("    + " + x for x in e["create"])
    w(f"  role changes ({len(e['role_changes'])}):")
    out.extend("    ~ " + x for x in e["role_changes"])
    w(f"  profile changes: {e['profile_changes'] or 'none'}")
    w(f"  designations to add to master: {e['designations_to_add_to_master'] or 'none'}")
    w(f"== RETIRE TEST ACCOUNTS ({len(p['retire_test_accounts'])})")
    for r in p["retire_test_accounts"]:
        w(f"  - {r['code']} {r['name']} [{r['role']}] sessions={r['live_sessions_to_revoke']} links={r['manager_links_to_close']}"
          f" map={r['mappings_to_close']} areas={r['area_assignments_to_close']} customers={r['customer_assignments_to_close']}")
    w(f"== KEPT ACTIVE WHILE A CODE QUESTION IS OPEN: {p['protected_pending_code_decision'] or 'none'}")
    w(f"== ACTIVE BUT NOT IN SOURCE ({len(p['active_not_in_source'])})")
    for r in p["active_not_in_source"]:
        w(f"  ? {r['code']} {r['name']} [{r['role']}] -> {r['action']} links={r['manager_links_to_close']}"
          f" areas={r['area_assignments_to_close']} customers={r['customer_assignments_to_close']}")
    ml = p["manager_links"]
    w(f"== MANAGER LINKS active={ml['active_now']} keep={ml['keep']} close={len(ml['close'])} open={len(ml['open'])}")
    w("  close: " + ", ".join(ml["close"]))
    w("  open:  " + ", ".join(ml["open"]))
    tm = p["territory_mappings"]
    w(f"== TERRITORY MAPPINGS active={tm['active_now']} keep={len(tm['keep'])} close={len(tm['close'])} open={len(tm['open'])}")
    for o in tm["open"]:
        w(f"  + {o['code']}: {o['designation']} @ {o['territory']} (parent {o['parent']}) manager={o['manager']} [{o['how']}]")
    w(f"== AREA ASSIGNMENTS TO CLOSE ({len(p['area_assignments_to_close'])}): {p['area_assignments_to_close']}")
    w(f"== CUSTOMER ASSIGNMENTS TO CLOSE: {p['customer_assignments_to_close']}")
    w(f"== CUSTOMER MASTER: {p['customer_master']}")
    w(f"== WORKFLOW AFFECTED: {json.dumps(p['workflow_affected'])}")
    w(f"== EXPECTED AFTER APPLY: {p['expected_after_apply']}")
    w(f"plan_sha256 = {p['plan_sha256']}   (DRY RUN: nothing was written)")
    return "\n".join(out)


def backup_database(url, directory: str, label: str = "client_hierarchy_cutover") -> str:
    """COPY_ONLY + CHECKSUM backup, then RESTORE VERIFYONLY (SQL Server). Raises on any failure."""
    from sqlalchemy import create_engine
    if url.get_backend_name() != "mssql":
        raise RuntimeError("backup is only automated for SQL Server")
    path = ntpath.join(directory, f"{url.database}_before_{label}_{datetime.now():%Y%m%d_%H%M%S}.bak")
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
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--code-alias", action="append", default=[], help="SOURCE=DB, e.g. MED163=MED169")
    ap.add_argument("--others", choices=("deactivate", "hold"), default="deactivate",
                    help="active employees missing from the source (decision D3)")
    ap.add_argument("--doctors", choices=("keep", "reset"), default="keep", help="2026-12-23 doctor master (D6)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verify", action="store_true", help="read-only end-state check after an apply")
    ap.add_argument("--apply", action="store_true", help="write the plan (needs --plan-hash and --backup-dir)")
    ap.add_argument("--plan-hash", help="plan_sha256 printed by the dry run the owner approved")
    ap.add_argument("--backup-dir", help="folder ON THE SQL SERVER MACHINE for the verified backup")
    a = ap.parse_args()
    aliases = dict(x.upper().split("=", 1) for x in a.code_alias)
    src, problems = load_sources()
    from sqlalchemy import event

    from app.db.session import SessionLocal, engine
    if not a.apply and engine.url.get_backend_name() == "sqlite":
        @event.listens_for(engine, "connect")
        def _ro(dbapi_conn, _):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA query_only=ON")

    if a.verify:
        conn = engine.connect()
        try:
            bad = verify(conn, src)
        finally:
            conn.rollback()
            conn.close()
        print("\n".join(f"  FAIL {b}" for b in bad) or "  all checks passed")
        print("VERIFY:", "FAILED" if bad else "OK", "(read-only)")
        return 1 if bad else 0

    if not a.apply:
        conn = engine.connect()
        try:
            plan = build_plan(conn, src, problems, aliases, a.others, a.doctors)
        finally:
            conn.rollback()
            conn.close()
        shown = {k: v for k, v in plan.items() if k != "ops"}
        print(json.dumps(shown, indent=1, default=str) if a.json else render(plan))
        return 0

    # ------------------------------------------------------------------ apply
    if problems:
        print("REFUSING: the source files have problems:", *problems, sep="\n  - ")
        return 5
    if not a.plan_hash or not a.backup_dir:
        print("REFUSING: --apply needs --plan-hash (from the approved dry run) and --backup-dir.")
        return 4
    db = SessionLocal()
    try:
        plan = build_plan(db.connection(), src, problems, aliases, a.others, a.doctors)
        db.rollback()
        if plan["plan_sha256"] != a.plan_hash:
            print("REFUSING: --plan-hash does not match the plan recomputed from the current database. Re-run the dry run.")
            return 2
        if plan["held_for_owner"]:
            print("REFUSING: items are still held for the owner:", *plan["held_for_owner"], sep="\n  - ")
            return 3
        print("backup:", backup_database(engine.url, a.backup_dir))
        plan = build_plan(db.connection(), src, problems, aliases, a.others, a.doctors)  # nothing changed since?
        if plan["plan_sha256"] != a.plan_hash:
            print("REFUSING: the database changed while the backup ran. Nothing was written.")
            db.rollback()
            return 2
        done = execute(db, plan, src)
        bad = verify(db.connection(), src, plan)
        if bad:
            db.rollback()
            print("ROLLED BACK: the end-state checks failed; nothing was written.", *bad, sep="\n  - ")
            return 6
        db.commit()
        print("APPLIED in one transaction:", json.dumps(done))
        print("Run `python scripts/client_hierarchy_cutover.py --verify` to re-check at any time.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
