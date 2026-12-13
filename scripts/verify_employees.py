"""READ-ONLY employee/database health check. Safe to run on any database at any time.

    python scripts/verify_employees.py
    python scripts/verify_employees.py --xlsx "<ExportXLS_users (1).xlsx>" --active-xlsx "<ExportXLS_users.xlsx>"
    python scripts/verify_employees.py --json

It only ever issues SELECT statements (every statement is checked before it is sent, the connection is rolled back
at the end, and SQLite is opened with ``PRAGMA query_only``). Mobile numbers, e-mails and other personal data are
never printed: only Registration Codes and counts.

Exit status: 0 = nothing wrong, 1 = at least one ERROR finding (WARN findings do not change it), 2 = cannot connect.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HIERARCHY_CSV = ROOT / "seed" / "data" / "client_employees" / "hierarchy_proposed.csv"
ADMIN_CODE = "MED01"
_READ_ONLY = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def q(conn, sql: str, **params):
    """Run one statement, refusing anything that is not a plain SELECT."""
    from sqlalchemy import text
    if not _READ_ONLY.match(sql) or ";" in sql.strip().rstrip(";"):
        raise RuntimeError(f"verify_employees is read-only; refused statement: {sql[:60]}")
    return conn.execute(text(sql), params)


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").replace("\t", " ")).strip().upper()


def _last10(s) -> str:
    return re.sub(r"\D", "", str(s or ""))[-10:]


def _identity(conn, url) -> dict:
    info = {"dialect": url.get_backend_name(), "host": url.host or "(local file)", "port": url.port,
            "database": url.database, "username": url.username}  # never the password
    if url.get_backend_name() == "mssql":
        row = q(conn, "select cast(@@SERVERNAME as nvarchar(200)), cast(DB_NAME() as nvarchar(200))").fetchone()
        info["server_name"], info["connected_database"] = row[0], row[1]
    return info


def _alembic(conn) -> dict:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    heads = sorted(ScriptDirectory.from_config(cfg).get_heads())
    current = None
    if inspect(conn).has_table("alembic_version"):
        current = sorted(r[0] for r in q(conn, "select version_num from alembic_version"))
    return {"current": current, "head": heads, "up_to_date": current == heads}


def _users(conn) -> dict:
    sc = lambda sql, **p: q(conn, sql, **p).scalar() or 0  # noqa: E731
    base = "from users u join roles r on r.id=u.role_id where u.is_deleted=0"
    dem = ("select 1 from audit_logs a where a.action='EMPLOYEE_MIGRATION_DEACTIVATED' and a.entity_type='users' "
           "and a.entity_id=cast(u.id as varchar(20))")
    imp = ("select 1 from audit_logs a where a.action='EMPLOYEE_MIGRATION_IMPORTED' and a.entity_type='users' "
           "and a.entity_id=cast(u.id as varchar(20))")
    former = ("exists (select 1 from employee_profiles p where p.user_id=u.id "
              "and p.resignation_date is not null and p.resignation_date<>'')")
    return {
        "total": sc(f"select count(*) {base}"),
        "admins": sc(f"select count(*) {base} and r.code='ADMIN'"),
        "active_employees": sc(f"select count(*) {base} and r.code<>'ADMIN' and u.is_active=1"),
        "former_employees": sc(f"select count(*) {base} and r.code<>'ADMIN' and u.is_active=0 and ({former} or exists ({imp}))"),
        "demo_or_deactivated": sc(f"select count(*) {base} and r.code<>'ADMIN' and u.is_active=0 and exists ({dem})"),
        "inactive_other": sc(f"select count(*) {base} and r.code<>'ADMIN' and u.is_active=0 and not ({former}) "
                             f"and not exists ({imp}) and not exists ({dem})"),
        "active_without_registration_code": sc(f"select count(*) {base} and r.code<>'ADMIN' and u.is_active=1 and u.registration_code is null"),
    }


def _imported(conn) -> dict:
    sc = lambda sql: q(conn, sql).scalar() or 0  # noqa: E731
    acts = {a: sc(f"select count(*) from audit_logs where action='{a}'") for a in
            ("EMPLOYEE_MIGRATION_IMPORTED", "EMPLOYEE_MIGRATION_DEACTIVATED", "EMPLOYEE_MIGRATION_CUSTOMER_REASSIGNED",
             "EMPLOYEE_HIERARCHY_PROPOSED")}
    dup = [r[0] for r in q(conn, "select entity_id from audit_logs where action='EMPLOYEE_MIGRATION_IMPORTED' "
                                 "group by entity_id having count(*)>1")]
    return {"audit_rows": acts, "distinct_users_imported": sc(
        "select count(distinct entity_id) from audit_logs where action='EMPLOYEE_MIGRATION_IMPORTED'"),
        "imported_users_still_active": sc(
            "select count(*) from users u where u.is_deleted=0 and u.is_active=1 and exists (select 1 from audit_logs a where "
            "a.action='EMPLOYEE_MIGRATION_IMPORTED' and a.entity_id=cast(u.id as varchar(20)))"),
        "imported_users_inactive": sc(
            "select count(*) from users u where u.is_deleted=0 and u.is_active=0 and exists (select 1 from audit_logs a where "
            "a.action='EMPLOYEE_MIGRATION_IMPORTED' and a.entity_id=cast(u.id as varchar(20)))"),
        "users_imported_more_than_once": dup}


def _codes(conn) -> dict:
    dup = [r[0] for r in q(conn, "select registration_code from users where is_deleted=0 and registration_code is not null "
                                 "group by registration_code having count(*)>1")]
    allc = [r[0] for r in q(conn, "select registration_code from users where is_deleted=0 and registration_code is not null")]
    odd = sorted(c for c in allc if not re.fullmatch(r"MED\d{2,5}", c))
    return {"duplicates": sorted(dup), "non_MED_format": odd, "with_code": len(allc)}


def _db_people(conn) -> dict:
    rows = q(conn, "select u.id, u.registration_code, u.full_name, u.phone, u.is_active, r.code "
                   "from users u join roles r on r.id=u.role_id where u.is_deleted=0 and u.registration_code is not null")
    return {r[1]: {"id": r[0], "name": r[2], "phone": r[3], "active": bool(r[4]), "role": r[5]} for r in rows}


def _mappings(conn) -> dict:
    ids = {r[0]: r[1] for r in q(conn, "select id, registration_code from users where is_deleted=0")}
    out = {}
    for emp, desig, mgr in q(conn, "select m.employee_id, d.name, m.manager_id from employee_territory_mappings m "
                                   "join designations d on d.id=m.designation_id where m.is_active=1 and m.is_deleted=0"):
        if ids.get(emp):
            out[ids[emp]] = {"designation": _norm(desig), "reports_to": ids.get(mgr) if mgr else None}
    return out


def _compare_hierarchy(conn, people, csv_path: Path) -> dict:
    if not csv_path.exists():
        return {"file": str(csv_path.name), "found": False}
    src = {r["reg_code"].strip().upper(): r for r in csv.DictReader(open(csv_path, encoding="utf-8"))}
    maps, missing, desig, boss, inactive = _mappings(conn), [], [], [], []
    for c, r in src.items():
        p = people.get(c)
        if not p:
            missing.append(c)
            continue
        if c == ADMIN_CODE:
            continue
        if not p["active"]:
            inactive.append(c)
        m = maps.get(c)
        if m is None:
            desig.append(f"{c}: no active territory mapping")
            continue
        if m["designation"] != _norm(r["designation"]):
            desig.append(f"{c}: DB {m['designation']} / file {_norm(r['designation'])}")
        want = r["reports_to"].strip().upper() or None
        if (m["reports_to"] or None) != want:
            boss.append(f"{c}: DB reports to {m['reports_to']} / file {want}")
    extra = sorted(c for c, p in people.items() if p["active"] and p["role"] != "ADMIN" and c not in src)
    return {"file": csv_path.name, "found": True, "codes_in_file": len(src), "missing_in_db": sorted(missing),
            "inactive_in_db": sorted(inactive), "designation_mismatch": desig, "reporting_line_mismatch": boss,
            "active_in_db_but_not_in_file": extra}


def _compare_workbook(people, xlsx, active_xlsx) -> dict:
    from scripts.employee_audit import code_of, load_sheet
    out = {}
    header, data, _ = load_sheet(xlsx)
    col = {h: i for i, h in enumerate(header)}
    codes = {code_of(r[col["Reg.Code"]])[0]: r for r in data if code_of(r[col["Reg.Code"]])[0]}
    active = None
    if active_xlsx:
        h2, d2, _ = load_sheet(active_xlsx)
        c2 = {h: i for i, h in enumerate(h2)}
        active = {code_of(r[c2["Reg.Code"]])[0] for r in d2}
    missing, name_diff, phone_diff, act_diff = [], [], [], []
    for c, r in codes.items():
        if c == ADMIN_CODE:
            continue
        p = people.get(c)
        if not p:
            missing.append(c)
            continue
        if _norm(r[col["Name"]]) != _norm(p["name"]):
            name_diff.append(c)
        if _last10(r[col["Mob. No."]]) != _last10(p["phone"]):
            phone_diff.append(c)
        if active is not None and (c in active) != p["active"]:
            act_diff.append(f"{c}: workbook {'active' if c in active else 'former'} / DB {'active' if p['active'] else 'inactive'}")
    out.update(workbook_rows=len(codes), workbook_active=None if active is None else len(active), missing_in_db=sorted(missing),
               name_mismatch=sorted(name_diff), mobile_mismatch=sorted(phone_diff), active_state_mismatch=act_diff)
    return out


def collect(conn, url, xlsx=None, active_xlsx=None, hierarchy_csv: Path = HIERARCHY_CSV) -> dict:
    r = {"identity": _identity(conn, url), "alembic": _alembic(conn), "users": _users(conn), "imported": _imported(conn),
         "codes": _codes(conn)}
    people = _db_people(conn)
    r["source_hierarchy"] = _compare_hierarchy(conn, people, hierarchy_csv)
    r["source_workbook"] = _compare_workbook(people, xlsx, active_xlsx) if xlsx else None
    f: list[tuple[str, str]] = []
    a = r["alembic"]
    if a["current"] is None:
        f.append(("ERROR", "alembic_version table is missing: run `alembic upgrade head`"))
    elif not a["up_to_date"]:
        f.append(("ERROR", f"schema is at {a['current']} but head is {a['head']}: run `alembic upgrade head`"))
    if r["codes"]["duplicates"]:
        f.append(("ERROR", f"duplicate registration codes: {r['codes']['duplicates']}"))
    if r["imported"]["users_imported_more_than_once"]:
        f.append(("ERROR", f"users imported more than once (audit): {r['imported']['users_imported_more_than_once']}"))
    if r["users"]["active_without_registration_code"]:
        f.append(("WARN", f"{r['users']['active_without_registration_code']} active non-admin users have no registration code (cannot log in)"))
    if r["codes"]["non_MED_format"]:
        f.append(("WARN", f"codes not in MED<number> format: {r['codes']['non_MED_format']}"))
    if r["imported"]["audit_rows"]["EMPLOYEE_MIGRATION_IMPORTED"] == 0:
        f.append(("WARN", "no employee import has been applied to this database (see project-docs/EMPLOYEE_SETUP.md)"))
    h = r["source_hierarchy"]
    if h.get("found"):
        for key, label in (("missing_in_db", "codes in hierarchy file missing in DB"), ("designation_mismatch", "designation mismatches"),
                           ("reporting_line_mismatch", "reporting-line mismatches"), ("inactive_in_db", "hierarchy-file employees inactive in DB"),
                           ("active_in_db_but_not_in_file", "active DB employees not in hierarchy file")):
            if h[key]:
                f.append(("ERROR" if key != "active_in_db_but_not_in_file" else "WARN", f"{label}: {h[key][:15]}"))
    w = r["source_workbook"]
    if w:
        for key, label in (("missing_in_db", "workbook codes missing in DB"), ("active_state_mismatch", "active/former state differs"),
                           ("name_mismatch", "name differs"), ("mobile_mismatch", "mobile differs")):
            if w[key]:
                f.append(("ERROR" if key in ("missing_in_db", "active_state_mismatch") else "WARN", f"{label}: {w[key][:15]}"))
    elif not xlsx:
        f.append(("INFO", "workbook not supplied: only the committed hierarchy file was compared (pass --xlsx/--active-xlsx for a full check)"))
    r["findings"] = [{"level": lv, "message": m} for lv, m in f]
    r["status"] = "ERRORS" if any(lv == "ERROR" for lv, _ in f) else "OK"
    return r


def render(r: dict) -> str:
    i, a, u, im, c, h = r["identity"], r["alembic"], r["users"], r["imported"], r["codes"], r["source_hierarchy"]
    L = ["== Database identity ==",
         f"  {i['dialect']}  host={i['host']}  port={i.get('port')}  database={i['database']}  user={i.get('username')}"]
    if "server_name" in i:
        L.append(f"  server name={i['server_name']}  connected database={i['connected_database']}")
    L += ["== Alembic ==", f"  current={a['current']}  head={a['head']}  up to date={a['up_to_date']}",
          "== Users ==", *(f"  {k.replace('_', ' '):42}{v}" for k, v in u.items()),
          "== Imported employees (audit trail) ==",
          *(f"  {k:42}{v}" for k, v in im["audit_rows"].items()),
          f"  {'distinct users imported':38}{im['distinct_users_imported']}",
          f"  {'imported, still active':38}{im['imported_users_still_active']}",
          f"  {'imported, inactive (former)':38}{im['imported_users_inactive']}",
          "== Registration codes ==", f"  with a code: {c['with_code']}  duplicates: {c['duplicates'] or 'none'}  "
          f"non-MED format: {c['non_MED_format'] or 'none'}",
          "== Source comparison =="]
    if h.get("found"):
        L.append(f"  {h['file']}: {h['codes_in_file']} codes; missing in DB: {len(h['missing_in_db'])}; designation mismatches: "
                 f"{len(h['designation_mismatch'])}; reporting-line mismatches: {len(h['reporting_line_mismatch'])}; "
                 f"inactive in DB: {len(h['inactive_in_db'])}; active in DB but not in file: {len(h['active_in_db_but_not_in_file'])}")
    else:
        L.append(f"  {h['file']}: NOT FOUND")
    w = r["source_workbook"]
    if w:
        L.append(f"  workbook: {w['workbook_rows']} rows; missing in DB: {len(w['missing_in_db'])}; name differs: {len(w['name_mismatch'])}; "
                 f"mobile differs: {len(w['mobile_mismatch'])}; active/former differs: {len(w['active_state_mismatch'])}")
    L.append("== Findings ==")
    L += [f"  [{f['level']}] {f['message']}" for f in r["findings"]] or ["  none"]
    L.append(f"RESULT: {r['status']}  (read-only: nothing was written)")
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--xlsx", help="full employee workbook (optional)")
    ap.add_argument("--active-xlsx", help="active-only employee workbook (optional)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    from sqlalchemy import event

    from app.db.session import engine
    if engine.url.get_backend_name() == "sqlite":
        @event.listens_for(engine, "connect")
        def _ro(dbapi_conn, _):  # noqa: ANN001
            dbapi_conn.execute("PRAGMA query_only=ON")
    try:
        conn = engine.connect()
    except Exception as exc:  # noqa: BLE001
        print(f"Cannot connect to the database ({type(exc).__name__}). Check DATABASE_URL in .env and that SQL Server is running.")
        return 2
    try:
        r = collect(conn, engine.url, a.xlsx, a.active_xlsx)
    finally:
        conn.rollback()
        conn.close()
    print(json.dumps(r, indent=1, default=str) if a.json else render(r))
    return 0 if r["status"] == "OK" else 1


if __name__ == "__main__":
    raise SystemExit(main())
