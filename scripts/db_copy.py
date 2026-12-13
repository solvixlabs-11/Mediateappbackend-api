"""Exact database copy via SQL Server backup/restore: backup + manifest on the source, manifest check on the target.

    python scripts/db_copy.py backup  --dir C:\\SqlBackups                 # DRY RUN: shows the plan, writes nothing
    python scripts/db_copy.py backup  --dir C:\\SqlBackups --run           # COPY_ONLY backup + RESTORE VERIFYONLY + manifest
    python scripts/db_copy.py check   --manifest <file>.manifest.json      # read-only: compare THIS database with the manifest

Safety
* `backup` never changes the database: BACKUP ... WITH COPY_ONLY only reads it (no effect on the backup chain) and the
  target file must not already exist (it never overwrites). `check` issues SELECT statements only.
* The manifest holds table names, row counts, identity values and counts - no names, mobiles or other personal data,
  and no password. The .bak itself DOES contain personal data: never commit or e-mail it (`*.bak` is git-ignored).
* The folder given to --dir must be writable by the SQL Server SERVICE ACCOUNT (not just by you).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import ntpath
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _run_all(cur, sql: str) -> None:
    cur.execute(sql)
    while cur.nextset():  # BACKUP/RESTORE finish only once every informational result set is consumed
        pass


def snapshot(conn) -> dict:
    """Read-only description of the connected database (no personal data)."""
    from sqlalchemy import text
    q = lambda s: conn.execute(text(s)).fetchall()  # noqa: E731
    tabs = q("select s.name, t.name, t.object_id from sys.tables t join sys.schemas s on s.schema_id=t.schema_id order by s.name, t.name")
    counts, identities = {}, {}
    for schema, name, oid in tabs:
        full = f"{schema}.{name}"
        counts[full] = int(conn.execute(text(f"select count_big(*) from [{schema}].[{name}]")).scalar())
        ident = conn.execute(text("select cast(IDENT_CURRENT(:t) as bigint) where OBJECTPROPERTY(:o,'TableHasIdentity')=1"),
                             {"t": f"[{schema}].[{name}]", "o": oid}).scalar()
        if ident is not None:
            identities[full] = int(ident)
    one = lambda s: conn.execute(text(s)).scalar()  # noqa: E731
    return {
        "database": one("select DB_NAME()"), "server": one("select cast(@@SERVERNAME as nvarchar(200))"),
        "sql_version": one("select cast(SERVERPROPERTY('ProductVersion') as varchar(30))"),
        "collation": one("select collation_name from sys.databases where name=DB_NAME()"),
        "alembic": sorted(r[0] for r in q("select version_num from alembic_version")) if q(
            "select 1 from sys.tables where name='alembic_version'") else None,
        "tables": len(tabs), "total_rows": sum(counts.values()), "foreign_keys": one("select count(*) from sys.foreign_keys"),
        "indexes": one("select count(*) from sys.indexes where object_id in (select object_id from sys.tables) and index_id>0"),
        "users": {
            "total": one("select count(*) from users where is_deleted=0"),
            "active": one("select count(*) from users where is_deleted=0 and is_active=1"),
            "with_registration_code": one("select count(*) from users where is_deleted=0 and registration_code is not null"),
            "employee_profiles": counts.get("dbo.employee_profiles"),
            "employee_territory_mappings": counts.get("dbo.employee_territory_mappings"),
            "imported_employees_audit": one("select count(*) from audit_logs where action='EMPLOYEE_MIGRATION_IMPORTED'"),
        },
        "row_counts": counts, "identity_current": identities,
    }


def cmd_backup(a) -> int:
    from sqlalchemy import create_engine, text

    from app.db.session import engine
    url = engine.url
    if url.get_backend_name() != "mssql":
        print("Only SQL Server databases can be backed up with this tool.")
        return 2
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = ntpath.join(a.dir, f"{url.database}_full_{stamp}.bak")
    man = Path(ROOT / "reports" / "db_copy" / f"{url.database}_full_{stamp}.manifest.json")
    with engine.connect() as c:
        snap = snapshot(c)
        c.rollback()
    print(f"Source : {snap['server']} / {snap['database']}  (SQL Server {snap['sql_version']}, collation {snap['collation']})")
    print(f"Content: {snap['tables']} tables, {snap['total_rows']} rows, {snap['foreign_keys']} foreign keys, alembic {snap['alembic']}")
    print(f"Users  : {snap['users']}")
    print(f"Backup : {bak}   (COPY_ONLY, CHECKSUM, never overwrites)")
    print(f"Manifest: {man}")
    if not a.run:
        print("DRY RUN - nothing was written. Re-run with --run to take the backup.")
        return 0
    eng = create_engine(url, isolation_level="AUTOCOMMIT")
    with eng.connect() as c:
        cur = c.connection.cursor()
        # NOINIT + a fresh unique name = a new file; BACKUP fails rather than overwrite a media set with a different name
        _run_all(cur, f"BACKUP DATABASE [{url.database}] TO DISK = N'{bak}' WITH COPY_ONLY, CHECKSUM, NOINIT, "
                      f"NAME = N'{url.database} full copy {stamp}', STATS = 25")
        _run_all(cur, f"RESTORE VERIFYONLY FROM DISK = N'{bak}' WITH CHECKSUM")
        cur.close()
        size, files = c.execute(text(
            "select top 1 cast(bs.backup_size/1048576.0 as decimal(12,2)), 1 from msdb.dbo.backupset bs join msdb.dbo.backupmediafamily m "
            "on m.media_set_id=bs.media_set_id where m.physical_device_name=:p order by bs.backup_set_id desc"), {"p": bak}).fetchone()
    sha = None
    try:
        h = hashlib.sha256()
        with open(bak, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        sha, disk_bytes = h.hexdigest(), os.path.getsize(bak)
    except OSError as exc:
        disk_bytes = None
        print(f"NOTE: backup is verified but this account cannot read the file ({type(exc).__name__}); compute the SHA-256 from an elevated shell.")
    man.parent.mkdir(parents=True, exist_ok=True)
    man.write_text(json.dumps({"created": datetime.now().isoformat(timespec="seconds"), "backup_file": ntpath.basename(bak),
                               "backup_size_mb": float(size), "file_bytes": disk_bytes, "sha256": sha, "verified": "RESTORE VERIFYONLY WITH CHECKSUM passed",
                               "snapshot": snap}, indent=1), encoding="utf-8")
    print(f"BACKUP OK and VERIFIED. size ~{size} MB, file bytes={disk_bytes}, sha256={sha}")
    print(f"Manifest written: {man}")
    return 0


def cmd_check(a) -> int:
    from app.db.session import engine
    want = json.loads(Path(a.manifest).read_text(encoding="utf-8"))["snapshot"]
    with engine.connect() as c:
        got = snapshot(c)
        c.rollback()
    bad = []
    for k in ("alembic", "tables", "total_rows", "foreign_keys", "indexes", "users", "collation"):
        if got[k] != want[k]:
            bad.append(f"{k}: expected {want[k]} / found {got[k]}")
    for t in sorted(set(want["row_counts"]) | set(got["row_counts"])):
        if want["row_counts"].get(t) != got["row_counts"].get(t):
            bad.append(f"rows {t}: expected {want['row_counts'].get(t)} / found {got['row_counts'].get(t)}")
    for t, v in want["identity_current"].items():
        if got["identity_current"].get(t) != v:
            bad.append(f"identity {t}: expected {v} / found {got['identity_current'].get(t)}")
    print(f"Target : {got['server']} / {got['database']}  (SQL Server {got['sql_version']})")
    print(f"Found  : {got['tables']} tables, {got['total_rows']} rows, alembic {got['alembic']}, users {got['users']}")
    if bad:
        print("MISMATCH (expected differences only if the source changed after the backup):")
        print(*(f"  - {b}" for b in bad), sep="\n")
        return 1
    print("MATCH: every table row count, identity value, FK/index count, user/employee count and the Alembic revision equal the manifest.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--dir", required=True, help="folder on the SQL Server machine, writable by the SQL Server service account")
    b.add_argument("--run", action="store_true", help="actually take the backup (default: dry run)")
    k = sub.add_parser("check")
    k.add_argument("--manifest", required=True)
    a = ap.parse_args()
    return cmd_backup(a) if a.cmd == "backup" else cmd_check(a)


if __name__ == "__main__":
    raise SystemExit(main())
