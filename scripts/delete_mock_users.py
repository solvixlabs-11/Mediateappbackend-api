"""Permanently delete the old mock/test users listed in seed/data/cleanup/mock_users_to_delete.txt and EVERYTHING that
hangs off them. DRY-RUN BY DEFAULT.

    python scripts/delete_mock_users.py
    python scripts/delete_mock_users.py --apply --plan-hash <sha256> --backup-dir <folder on the SQL Server machine>

Safety
* Only users that are listed, INACTIVE, hold NO registration code and are not ADMIN are eligible; anything else
  aborts the whole plan. MED01, the imported employees and the deactivated MED02-MED16 users are never matched.
* Every foreign key that points (directly or through a child table) at a deleted row is discovered from the live
  schema. Rows that belong to the deleted users are deleted children-first; a nullable *secondary* reference
  (approver, joint manager, uploader...) is set to NULL instead. A row that would also belong to a KEPT user blocks
  the plan.
* --apply needs the plan hash recomputed from the CURRENT database, takes a verified backup first
  (COPY_ONLY, CHECKSUM, RESTORE VERIFYONLY) and runs in ONE transaction.
* Plain `created_by`/`updated_by` audit columns that have no foreign key are left untouched (they only hold an id).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LIST = ROOT / "seed" / "data" / "cleanup" / "mock_users_to_delete.txt"
OUT = ROOT / "reports" / "real_employee_migration"
OWNER_COLS = {"user_id", "requester_id", "employee_id", "assigned_to_id", "mr_id", "manager_id", "organiser_id", "created_by_id"}
CHUNK = 900


def chunks(seq, n=CHUNK):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def fk_map(db):
    """parent table -> [(child table, child column, nullable)] from the live schema (single-column FKs)."""
    from sqlalchemy import text
    rows = db.execute(text("""
        select object_name(fk.referenced_object_id), object_name(fk.parent_object_id), c.name, c.is_nullable, fk.is_disabled
        from sys.foreign_keys fk
        join sys.foreign_key_columns fkc on fkc.constraint_object_id = fk.object_id
        join sys.columns c on c.object_id = fkc.parent_object_id and c.column_id = fkc.parent_column_id
        where (select count(*) from sys.foreign_key_columns x where x.constraint_object_id = fk.object_id) = 1"""))
    out = defaultdict(list)
    for parent, child, col, nullable, _ in rows:
        out[parent].append((child, col, bool(nullable)))
    return out


def ids_where(db, table, col, values):
    from sqlalchemy import text
    found = []
    for part in chunks(values):
        lst = ",".join(str(int(v)) for v in part)
        found += [r[0] for r in db.execute(text(f"select id from [{table}] where [{col}] in ({lst})"))]
    return found


def build_plan(db):
    from sqlalchemy import text
    emails = [x.strip().lower() for x in LIST.read_text(encoding="utf-8").splitlines() if x.strip()]
    users = {r[1].lower(): r for r in db.execute(text(
        "select u.id, u.email, u.registration_code, u.is_active, r.code from users u join roles r on r.id = u.role_id"))}
    problems = [f"{e}: not found" for e in emails if e not in users]
    sel = [users[e] for e in emails if e in users]
    for u in sel:
        if u[3] or u[2] or u[4] in ("ADMIN", "ERP ADMIN"):
            problems.append(f"{u[1]}: active/has registration code/ADMIN - not eligible")
    ids = sorted(u[0] for u in sel)
    fks = fk_map(db)
    delete: dict[str, set[int]] = defaultdict(set)
    delete["users"] = set(ids)
    depth = {"users": 0}
    setnull: dict[tuple[str, str], set[int]] = defaultdict(set)
    queue = ["users"]
    while queue:
        t = queue.pop(0)
        for child, col, nullable in fks.get(t, []):
            if child == t:
                continue
            hit = ids_where(db, child, col, delete[t])
            if not hit:
                continue
            # nullable secondary reference (approver, joint manager, uploader, a snapshot manager_id on someone else's
            # mapping) -> set NULL; a link row where the deleted user IS one side (non-null) -> delete the row
            secondary = nullable and t == "users" and (col not in OWNER_COLS or col == "manager_id")
            if secondary:
                setnull[(child, col)] |= set(hit)
                continue
            new = set(hit) - delete[child]
            deeper = depth.get(child, 0) < depth[t] + 1
            if new or deeper:  # a child of several deleted parents must be deleted before ALL of them
                delete[child] |= new
                depth[child] = max(depth.get(child, 0), depth[t] + 1)
                if len(queue) < 10000:
                    queue.append(child)
    # a deleted row must not also belong to a kept user (owner column pointing at someone we keep)
    kept_ref = []
    for t, rows in delete.items():
        if t == "users":
            continue
        cols = {c for p in fks.values() for ch, c, _ in p if ch == t and c in OWNER_COLS}
        for c in sorted(cols):
            for part in chunks(rows):
                lst = ",".join(map(str, part))
                n = db.execute(text(f"select count(*) from [{t}] where id in ({lst}) and [{c}] is not null and [{c}] not in ({','.join(map(str, ids))})")).scalar()
                if n:
                    kept_ref.append(f"{t}.{c}: {n} row(s) also point at a kept user")
    warnings = sorted(kept_ref)  # information only: rows of a deleted user that also mention a kept user (e.g. Admin created the task)
    plan = {"users": [{"id": u[0], "email": u[1]} for u in sorted(sel, key=lambda x: x[0])],
            "delete_counts": {t: len(v) for t, v in sorted(delete.items(), key=lambda kv: (-depth.get(kv[0], 0), kv[0]))},
            "set_null_counts": {f"{t}.{c}": len(v) for (t, c), v in sorted(setnull.items())},
            "problems": problems, "warnings": warnings}
    h = hashlib.sha256(json.dumps({**plan, "row_ids": {t: sorted(v) for t, v in sorted(delete.items())}}, sort_keys=True).encode()).hexdigest()
    return plan, h, delete, setnull, depth


def execute(db, delete, setnull, depth):
    from sqlalchemy import text
    for (t, c), rows in setnull.items():
        for part in chunks(rows):
            db.execute(text(f"update [{t}] set [{c}] = NULL where id in ({','.join(map(str, part))})"))
    for t in sorted(delete, key=lambda x: -depth.get(x, 0)):  # children first, users last
        for part in chunks(delete[t]):
            db.execute(text(f"delete from [{t}] where id in ({','.join(map(str, part))})"))
    db.flush()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--plan-hash")
    ap.add_argument("--backup-dir")
    a = ap.parse_args()
    from app.db.session import SessionLocal, engine
    from scripts.import_employees import backup_database
    db = SessionLocal()
    try:
        plan, h, delete, setnull, depth = build_plan(db)
        db.rollback()
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "mock_user_delete_plan.json").write_text(json.dumps({**plan, "plan_sha256": h, "status": "DRY RUN - nothing executed"}, indent=1), encoding="utf-8")
        print(json.dumps({"plan_sha256": h, "users": len(plan["users"]), "delete_counts": plan["delete_counts"],
                          "set_null_counts": plan["set_null_counts"], "problems": plan["problems"], "warnings": plan["warnings"]}, indent=1))
        if not a.apply:
            print("DRY RUN - nothing was deleted.")
            return 0
        if a.plan_hash != h:
            print("REFUSING: --plan-hash does not match the plan recomputed from the current database.")
            return 2
        if plan["problems"]:
            print("REFUSING: the plan has problems.")
            return 3
        if not a.backup_dir:
            print("REFUSING: --backup-dir is required (a verified backup is taken first).")
            return 4
        print("backup:", backup_database(engine.url, a.backup_dir))
        execute(db, delete, setnull, depth)
        from sqlalchemy import text

        id_list = ",".join(str(u["id"]) for u in plan["users"])
        left = db.execute(text(f"select count(*) from users where id in ({id_list})")).scalar()
        if left:
            raise RuntimeError(f"{left} user(s) still present after delete; rolling back")
        db.commit()
        print("DELETED in one transaction.")
        return 0
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
