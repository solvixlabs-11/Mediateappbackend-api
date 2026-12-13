"""READ-ONLY audit of the real client employee Excel against the database. Writes reports only.

    python scripts/employee_audit.py "<ExportXLS_users.xlsx>" [--subset "<active-only xlsx>"]

* SELECT queries only: never INSERT/UPDATE/DELETE/ALTER, never imports, deactivates or deletes anyone.
* The workbook is only read. Sensitive values (PAN, Aadhaar, bank, UAN/ESIC, licence, phone, email) are
  masked in every report; the plan keeps only a SHA-256 of each row's full normalized payload.
* Output: reports/real_employee_migration/ (12 files). The plan hash is deterministic.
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
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "reports" / "real_employee_migration"
SRC = ROOT / "seed" / "data" / "client_geo"

SENSITIVE = {"Email Address", "PAN Number", "UAN Number", "ESIC Number", "Driving Licence Number", "Alternative Mobile Number",
             "Aadhar No.", "A/C No.", "PAN No.", "Mob. No.", "D.O.B", "GUID", "Contact Person Name", "Name1"}
# source column -> (target table, target field, transformation, status)
MAPPING = {
    "Reg.Code": ("users", "registration_code", "normalize_reg_code (MED + number, min 2 digits); keep the client's code", "CONFIRMED"),
    "Name": ("users", "full_name", "trim, collapse whitespace/tabs", "CONFIRMED"),
    "Mob. No.": ("users", "phone", "digits only; must be a 10-digit Indian mobile; unique (sign-in identifier)", "CONFIRMED"),
    "Email Address": ("users", "email", "lower-case; blank => app derives <regcode>@mediate.com (users.email is NOT NULL, unique)", "CONFIRMED"),
    "PAN Number": ("employee_profiles", "pan_no", "upper-case, 10-char PAN format check", "CONFIRMED"),
    "UAN Number": ("employee_profiles", "uan_no", "digits", "CONFIRMED"),
    "ESIC Number": ("employee_profiles", "esic_no", "digits", "CONFIRMED"),
    "Driving Licence Number": ("employee_profiles", "driving_license", "trim", "CONFIRMED"),
    "Alternative Mobile Number": ("employee_profiles", "alt_phone", "digits", "CONFIRMED"),
    "Contact Person Name": ("employee_profiles", "contact_person_name", "trim", "CONFIRMED"),
    "D.O.B": ("employee_profiles", "dob", "stored as text (String 20); source uses DD-MM-YYYY", "CONFIRMED"),
    "Aadhar No.": ("employee_profiles", "aadhar_no", "digits/spaces", "CONFIRMED"),
    "D.O.J": ("employee_profiles", "doj", "stored as text (String 20)", "CONFIRMED"),
    "Delay Days": ("employee_profiles", "delay_days", "int", "CONFIRMED"),
    "Add1": ("employee_profiles", "address_line1", "trim", "CONFIRMED"),
    "Add2": ("employee_profiles", "address_line2", "trim", "CONFIRMED"),
    "Add3": ("employee_profiles", "address_line3", "trim", "CONFIRMED"),
    "PinCode": ("employee_profiles", "pincode", "string, 6-digit check", "CONFIRMED"),
    "Area": ("employee_profiles", "area_name", "text only; employee_profiles holds names, not master IDs", "CONFIRMED"),
    "City": ("employee_profiles", "city", "text only", "CONFIRMED"),
    "District": ("employee_profiles", "district", "text only", "CONFIRMED"),
    "State": ("employee_profiles", "state", "text only; spelling variants exist (see location_validation.csv)", "CONFIRMED"),
    "StateCode": ("employee_profiles", "state_code", "text; blank on 55 rows", "CONFIRMED"),
    "A/C No.": ("employee_profiles", "bank_account_no", "digits", "CONFIRMED"),
    "Name1": ("employee_profiles", "bank_beneficiary_name", "heading is 'Name1' - assumed bank beneficiary name (next to A/C No. and Branch)", "UNCERTAIN"),
    "Branch Name": ("employee_profiles", "bank_branch", "trim", "CONFIRMED"),
    "PAN No.": ("(none)", "(no field)", "second PAN-like column next to the bank block; no matching field and unclear meaning", "UNMAPPED"),
    "HQ Allowance": ("employee_profiles", "hq_allowance", "float", "CONFIRMED"),
    "Ex Allowance": ("employee_profiles", "ex_allowance", "float", "CONFIRMED"),
    "OS Allowance": ("employee_profiles", "os_allowance", "float", "CONFIRMED"),
    "Salary": ("employee_profiles", "salary", "float", "CONFIRMED"),
    "Mobile Exp.": ("employee_profiles", "mobile_exp", "float", "CONFIRMED"),
    "Internet Exp.": ("employee_profiles", "internet_exp", "float", "CONFIRMED"),
    "Per KM.": ("employee_profiles", "per_km_rate", "float", "CONFIRMED"),
    "RESG. DATE": ("(none)", "(no field)", "resignation date; users has no such column (needs approval to add) - kept in source only", "UNMAPPED"),
    "IS DEACTIVATED": ("users", "is_active (inverse) + employee_profiles.login_enabled", "TRUE => inactive and login disabled", "UNCERTAIN"),
    "IsApproved": ("(none)", "(no field)", "legacy ERP approval flag; no matching field; meaning not stated", "UNMAPPED"),
    "GUID": ("(none)", "(no field)", "legacy ERP identifier; no matching field", "UNMAPPED"),
}
NOT_IN_SOURCE = ["role (ADMIN/MANAGER/MR)", "manager for each MR", "IFSC", "designation/division/territory"]
PIN_RE = re.compile(r"[1-9]\d{5}")
STATE_RENAMES = {"ORISSA": "ODISHA"}  # suggestion only, never applied


def norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").replace("\t", " ")).strip().upper()


def digits(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def mask(v, keep=2) -> str:
    v = str(v or "")
    return "" if not v else ("*" * max(len(v) - keep, 1)) + v[-keep:]


def mask_email(e: str) -> str:
    return "" if not e else (e[:1] + "***@" + e.split("@")[-1] if "@" in e else mask(e))


def code_of(v):
    from app.common.validators import normalize_reg_code
    try:
        return normalize_reg_code(v), ""
    except ValueError as exc:
        return None, str(exc)


def load_sheet(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    info = [{"sheet": ws.title, "state": ws.sheet_state, "dims": ws.dimensions,
             "hidden_cols": [k for k, d in ws.column_dimensions.items() if d.hidden]} for ws in wb.worksheets]
    ws = wb.worksheets[0]
    rows = list(ws.iter_rows(values_only=True))
    return [str(h).strip() for h in rows[0]], rows[1:], info


def write_csv(name, header, rows):
    with open(OUT / name, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("xlsx")
    ap.add_argument("--subset")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    src_sha = hashlib.sha256(Path(a.xlsx).read_bytes()).hexdigest()
    header, data, sheets = load_sheet(a.xlsx)
    subset_ok = None
    if a.subset:
        _, sub, _ = load_sheet(a.subset)
        full = {tuple(r) for r in data}
        subset_ok = all(tuple(r) in full for r in sub)
    col = {h: i for i, h in enumerate(header)}
    g = lambda r, h: r[col[h]]  # noqa: E731

    # ---- 1. column inventory -------------------------------------------------------------------------
    inv = []
    for i, h in enumerate(header, start=1):
        vals = [r[i - 1] for r in data if r[i - 1] not in (None, "")]
        types = "/".join(sorted({type(v).__name__ for v in vals})) or "empty"
        ex = [mask(v) if h in SENSITIVE else str(v)[:30] for v in vals[:2]]
        t, f, tr, st = MAPPING.get(h, ("(none)", "(none)", "not recognised", "UNMAPPED"))
        inv.append([h, i, types, len(vals), len(data) - len(vals), " | ".join(ex), f"{t}.{f}", st, tr])
    write_csv("source_column_inventory.csv", ["source_column", "position", "data_type", "populated", "blank",
                                              "example_values_masked", "proposed_destination", "mapping_status", "transformation_or_validation"], inv)
    write_csv("employee_field_mapping.csv", ["Source Excel Column", "Actual Meaning", "Target Table", "Target Field", "Transformation", "Status"],
              [[h, h, *MAPPING[h][:2], MAPPING[h][2], MAPPING[h][3]] for h in header if h in MAPPING]
              + [[x, "NOT PRESENT IN EXCEL", "-", "-", "must come from the owner", "MISSING_SOURCE"] for x in NOT_IN_SOURCE])

    # ---- 2. normalise Excel rows ------------------------------------------------------------------
    emp = []
    for n, r in enumerate(data, start=2):
        code, code_err = code_of(g(r, "Reg.Code"))
        mob = digits(g(r, "Mob. No."))[-10:] if g(r, "Mob. No.") else ""
        mob_ok = bool(re.fullmatch(r"[6-9]\d{9}", mob))
        email = (g(r, "Email Address") or "").strip().lower()
        pin = (g(r, "PinCode") or "").strip()
        issues = []
        if not code:
            issues.append("invalid_reg_code")
        if not norm(g(r, "Name")):
            issues.append("missing_name")
        if not mob_ok:
            issues.append("invalid_mobile")
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            issues.append("invalid_email")
        if pin and not PIN_RE.fullmatch(pin):
            issues.append("invalid_pin")
        raw_name = str(g(r, "Name") or "")
        if raw_name != raw_name.strip() or "\t" in raw_name or "\n" in raw_name:
            issues.append("name_has_stray_whitespace")
        pan = g(r, "PAN Number") or ""
        if pan and not re.fullmatch(r"[A-Z]{5}\d{4}[A-Z]", pan.upper()):
            issues.append("invalid_pan_format")
        if pan.upper() == "ABCDE1234F" or (g(r, "Aadhar No.") or "").startswith("4589"):
            issues.append("looks_like_sample_or_test_data")
        payload = {h: ("" if r[i] is None else str(r[i]).strip()) for i, h in enumerate(header)}
        emp.append({"row": n, "code": code, "code_raw": g(r, "Reg.Code"), "name": norm(g(r, "Name")), "mobile": mob, "email": email,
                    "deactivated": bool(g(r, "IS DEACTIVATED")), "resg": g(r, "RESG. DATE"), "state": norm(g(r, "State")),
                    "district": norm(g(r, "District")), "city": norm(g(r, "City")), "area": norm(g(r, "Area")), "pin": pin,
                    "issues": issues, "payload_sha": hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()})
    summary = [[e["row"], e["code"] or e["code_raw"], e["name"], mask(e["mobile"], 4), mask_email(e["email"]),
                "INACTIVE" if e["deactivated"] else "ACTIVE", e["resg"].date().isoformat() if e["resg"] else "",
                "|".join(e["issues"])] for e in emp]
    write_csv("excel_employee_summary.csv", ["excel_row", "reg_code", "name", "mobile_masked", "email_masked", "status_in_source", "resignation_date", "validation_issues"], summary)

    # ---- 3. duplicates inside the Excel ------------------------------------------------------------
    dups = []
    for key, label in (("code", "reg_code"), ("mobile", "mobile"), ("email", "email"), ("name", "name")):
        groups = defaultdict(list)
        for e in emp:
            if e[key]:
                groups[e[key]].append(e)
        for k, es in sorted(groups.items()):
            if len(es) > 1:
                for e in es:
                    dups.append([label, mask(k, 4) if key in ("mobile", "email") else k, e["row"], e["code"], e["name"], len(es)])
    write_csv("duplicate_employee_records.csv", ["duplicate_on", "value", "excel_row", "reg_code", "name", "group_size"], dups)

    # ---- 4. database (SELECT only) -----------------------------------------------------------------
    from sqlalchemy import inspect, text

    from app.db.session import engine
    insp = inspect(engine)
    fk_cols = [(t, c) for t in insp.get_table_names() for fk in insp.get_foreign_keys(t)
               if fk["referred_table"] == "users" for c in fk["constrained_columns"]]
    created_by_tables = [t for t in insp.get_table_names() if any(c["name"] == "created_by" for c in insp.get_columns(t)) and t != "users"]
    with engine.connect() as c:
        ident = {"dialect": engine.url.get_backend_name(), "host": engine.url.host, "database": engine.url.database}
        users = [dict(r._mapping) for r in c.execute(text(
            "select u.id, u.registration_code, u.full_name, u.phone, u.email, u.is_active, u.is_deleted, r.code role_code, "
            "(select count(*) from employee_profiles p where p.user_id=u.id) has_profile from users u join roles r on r.id=u.role_id order by u.id"))]
        refs: dict[int, Counter] = defaultdict(Counter)
        for t, col_ in fk_cols:
            for uid, n in c.execute(text(f"select [{col_}], count(*) from [{t}] where [{col_}] is not null group by [{col_}]")):
                refs[uid][f"{t}.{col_}"] += n
        for t in created_by_tables:
            for uid, n in c.execute(text(f"select created_by, count(*) from [{t}] where created_by is not null group by created_by")):
                refs[uid][f"{t}.created_by(no FK)"] += n
        states = {norm(n): i for i, n in c.execute(text("select id, name from states where is_deleted=0"))}
        cities = defaultdict(dict)
        for i, s, n in c.execute(text("select id, state_id, name from cities where is_deleted=0")):
            cities[s][norm(n)] = i
        areas = defaultdict(set)
        for city_id, n in c.execute(text("select city_id, name from areas where is_deleted=0")):
            areas[city_id].add(norm(n))
        districts = {norm(n): norm(d or "") for n, d in c.execute(text("select name, description from master_items where type='DISTRICT' and is_deleted=0"))}
        active_assign = Counter()
        for m, r_ in c.execute(text("select manager_id, mr_id from manager_mr_assignments where unassigned_at is null and is_deleted=0")):
            active_assign[m] += 1
            active_assign[r_] += 1
        mgr_of = {r_: m for m, r_ in c.execute(text("select manager_id, mr_id from manager_mr_assignments where unassigned_at is null and is_deleted=0"))}

    by_code = {u["registration_code"]: u for u in users if u["registration_code"]}
    by_phone = defaultdict(list)
    by_name = defaultdict(list)
    for u in users:
        by_phone[digits(u["phone"])[-10:]].append(u)
        by_name[norm(u["full_name"])].append(u)

    # ---- 5. compare --------------------------------------------------------------------------------
    cmp_rows, conflicts, matched_ids, code_holders = [], [], set(), set()
    for e in emp:
        u = by_code.get(e["code"]) if e["code"] else None
        status, note, uid = "", "", ""
        if "invalid_reg_code" in e["issues"] or "invalid_mobile" in e["issues"] or "missing_name" in e["issues"]:
            status = "INVALID_SOURCE_RECORD"
        elif u:
            uid = u["id"]
            pm = digits(u["phone"])[-10:] == e["mobile"]
            nm = norm(u["full_name"]) == e["name"]
            if pm:
                status = "MATCH_CODE_AND_MOBILE" + ("" if nm else "_NAME_DIFFERS")
                matched_ids.add(u["id"])
            elif not digits(u["phone"]):
                status = "CODE_MATCH_DB_MOBILE_EMPTY"
                matched_ids.add(u["id"])
            else:
                code_holders.add(u["id"])
                status, note = "CONFLICT_CODE_EXISTS_WITH_DIFFERENT_MOBILE", f"db mobile {mask(digits(u['phone'])[-10:], 4)} vs source {mask(e['mobile'], 4)}"
                conflicts.append([e["code"], e["row"], e["name"], u["id"], u["full_name"], u["role_code"], note])
        elif by_phone.get(e["mobile"]):
            o = by_phone[e["mobile"]][0]
            status, note = "CONFLICT_MOBILE_BELONGS_TO_OTHER_USER", f"user {o['id']} ({o['role_code']}) holds this mobile with code {o['registration_code'] or 'none'}"
            conflicts.append([e["code"], e["row"], e["name"], o["id"], o["full_name"], o["role_code"], note])
        elif by_name.get(e["name"]):
            status, note = "POSSIBLE_MATCH_BY_NAME_ONLY_REVIEW", f"{len(by_name[e['name']])} user(s) share this name; not merged"
        else:
            status = "NEW_NOT_IN_DATABASE"
        e["status"], e["db_user_id"] = status, uid
        cmp_rows.append([e["row"], e["code"] or e["code_raw"], e["name"], "INACTIVE" if e["deactivated"] else "ACTIVE", status, uid,
                         u["role_code"] if u else "", note])
    write_csv("existing_vs_source_comparison.csv", ["excel_row", "reg_code", "name", "source_status", "comparison", "db_user_id", "db_role", "note"], cmp_rows)
    write_csv("registration_code_conflicts.csv", ["reg_code", "excel_row", "source_name", "db_user_id", "db_name", "db_role", "conflict"], conflicts)

    # ---- 6. locations ------------------------------------------------------------------------------
    alias_ok = {}
    ap_ = SRC / "district_alias_proposed.csv"
    if ap_.exists():
        for r in csv.DictReader(open(ap_, encoding="utf-8")):
            if r["approved"].strip().upper() == "YES":
                alias_ok[norm(r["client_district"])] = norm(r["proposed_lgd_district"])
    loc_rows, loc_ok = [], 0
    for e in emp:
        why, sid = [], None
        s = e["state"].rstrip(". ")
        if s in states:
            sid, sres = states[s], "EXACT"
        else:
            sug = STATE_RENAMES.get(s) or (difflib.get_close_matches(s, states, n=1, cutoff=0.8) or [None])[0]
            sres = f"NOT_FOUND (suggestion only: {sug})" if sug else "NOT_FOUND"
            why.append("state")
        if e["state"] != s:
            why.append("state_has_trailing_punctuation")
        cid, cres = None, "NOT_CHECKED"
        if sid:
            cid = cities[sid].get(e["city"])
            if cid:
                cres = "EXACT"
            else:
                sug = (difflib.get_close_matches(e["city"], cities[sid], n=1, cutoff=0.8) or [None])[0]
                cres = f"NOT_FOUND (suggestion only: {sug})" if sug else "NOT_FOUND"
                why.append("city")
        if e["district"] in districts:
            dres = "EXACT"
        elif alias_ok.get(e["district"]) in districts:
            dres = f"VIA_APPROVED_ALIAS ({alias_ok[e['district']]})"
        else:
            sug = (difflib.get_close_matches(e["district"], districts, n=1, cutoff=0.8) or [None])[0]
            dres = f"NOT_FOUND (suggestion only: {sug})" if sug else "NOT_FOUND"
            why.append("district")
        if cid:
            ares = "EXACT" if e["area"] in areas[cid] else ("SAME_AS_CITY" if e["area"] == e["city"] else "NOT_FOUND_UNDER_CITY")
        else:
            ares = "NOT_CHECKED"
        if e["pin"] and not PIN_RE.fullmatch(e["pin"]):
            why.append("pin_invalid")
        status = "RESOLVED" if not why else "UNRESOLVED"
        loc_ok += status == "RESOLVED"
        e["loc_status"], e["loc_why"] = status, why
        loc_rows.append([e["row"], e["code"], e["name"], e["state"], sres, e["district"], dres, e["city"], cres, e["area"], ares, mask(e["pin"], 3), status, "|".join(why)])
    write_csv("location_validation.csv", ["excel_row", "reg_code", "name", "source_state", "state_result", "source_district", "district_result",
                                          "source_city", "city_result", "source_area", "area_result", "pin_masked", "location_status", "unresolved_parts"], loc_rows)

    # ---- 7. managers / MRs --------------------------------------------------------------------------
    write_csv("manager_mr_mapping_review.csv", ["excel_row", "reg_code", "name", "db_role_if_matched", "db_current_manager_id", "source_manager", "status"],
              [[e["row"], e["code"], e["name"], next((u["role_code"] for u in users if u["id"] == e["db_user_id"]), ""),
                mgr_of.get(e["db_user_id"], ""), "", "NO_MANAGER_OR_ROLE_COLUMN_IN_SOURCE"] for e in emp])

    # ---- 8. historical references of existing users --------------------------------------------------
    hist, cats = [], Counter()
    for u in users:
        r_ = refs.get(u["id"], Counter())
        non_session = {k: v for k, v in r_.items() if not k.startswith("refresh_tokens.")}
        if u["role_code"] == "ADMIN" and u["registration_code"] == "MED01":
            cat = "C_ADMIN_MED01"
        elif u["id"] in matched_ids:
            cat = "D_REAL_CLIENT_USER_ALREADY_PRESENT"
        elif u["id"] in code_holders:
            cat = "B2_DEMO_USER_HOLDING_A_CLIENT_CODE_WITH_HISTORY" if non_session else "A2_DEMO_USER_HOLDING_A_CLIENT_CODE_NO_HISTORY"
        elif non_session:
            cat = "B_NOT_IN_CLIENT_EXCEL_WITH_HISTORY"
        else:
            cat = "A_NOT_IN_CLIENT_EXCEL_NO_HISTORY"
        cats[cat] += 1
        u["cat"] = cat
        hist.append([u["id"], u["registration_code"] or "", u["full_name"], u["role_code"], "ACTIVE" if u["is_active"] and not u["is_deleted"] else "INACTIVE",
                     sum(non_session.values()), sum(r_.values()) - sum(non_session.values()),
                     "; ".join(f"{k}={v}" for k, v in sorted(non_session.items())), cat])
    write_csv("historical_reference_audit.csv", ["user_id", "reg_code", "name", "role", "status", "history_rows", "session_token_rows_only", "references", "category"], hist)

    # ---- 9. unresolved + plan ------------------------------------------------------------------------
    unresolved = []
    plan_rows = []
    for e in emp:
        reasons = list(e["issues"])
        if e["status"].startswith(("CONFLICT", "INVALID", "POSSIBLE")):
            reasons.append(e["status"])
        if e["status"] == "NEW_NOT_IN_DATABASE":
            reasons.append("role_not_in_source")
        if e["loc_status"] == "UNRESOLVED":
            reasons.append("location:" + ",".join(e["loc_why"]))
        if e["status"] == "NEW_NOT_IN_DATABASE":
            action = "HOLD_NEEDS_ROLE" if not any(x.startswith(("invalid", "missing")) for x in e["issues"]) else "HOLD_INVALID"
        elif e["status"].startswith("MATCH") or e["status"] == "CODE_MATCH_DB_MOBILE_EMPTY":
            action = "LINK_EXISTING_UPDATE_PROFILE_PENDING_APPROVAL"
        else:
            action = "HOLD_" + e["status"]
        if reasons:
            unresolved.append([e["row"], e["code"] or e["code_raw"], e["name"], action, "; ".join(reasons)])
        plan_rows.append({"excel_row": e["row"], "reg_code": e["code"], "db_user_id": e["db_user_id"] or None, "action": action,
                          "target_active": not e["deactivated"], "payload_sha256": e["payload_sha"]})
    write_csv("unresolved_employee_records.csv", ["excel_row", "reg_code", "name", "proposed_action", "reasons"], unresolved)
    plan = {"source_sha256": src_sha, "excel_rows": len(emp), "employees": plan_rows,
            "existing_user_proposals": [{"user_id": u["id"], "category": u["cat"],
                                         "proposal": {"A": "soft-deactivate - no history", "A2": "free the client code, then soft-deactivate - no history",
                                                      "B": "soft-deactivate, keep all history, never delete",
                                                      "B2": "free the client code for the real employee, then soft-deactivate; keep all history",
                                                      "C": "keep as ADMIN", "D": "keep and update profile"}[u["cat"].split("_")[0]]} for u in users]}
    plan_hash = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    (OUT / "proposed_employee_import_plan.json").write_text(json.dumps({**plan, "plan_sha256": plan_hash, "db": ident,
                                                                        "status": "PROPOSAL ONLY - nothing executed"}, indent=1), encoding="utf-8")

    # ---- 10. summary --------------------------------------------------------------------------------
    st = Counter(e["status"] for e in emp)
    act = Counter(p["action"] for p in plan_rows)
    uniq = len({e["code"] for e in emp if e["code"]})
    res = {"source_file_sha256": src_sha, "sheets": sheets, "subset_file_contained": subset_ok, "excel_rows": len(emp), "unique_reg_codes": uniq,
           "active_in_source": sum(not e["deactivated"] for e in emp), "inactive_in_source": sum(e["deactivated"] for e in emp),
           "db_users": len(users), "comparison": dict(st), "duplicates_rows": len(dups), "invalid_or_incomplete": sum(bool(e["issues"]) for e in emp),
           "locations_resolved": loc_ok, "locations_unresolved": len(emp) - loc_ok, "confirmed_manager_mr": 0,
           "existing_user_categories": dict(cats), "plan_actions": dict(act), "plan_sha256": plan_hash, "db": ident}
    (OUT / "audit_numbers.json").write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
    print(json.dumps(res, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
