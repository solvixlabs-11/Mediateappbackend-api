"""Retire every user except the permanent Admin, then re-seed the approved mock accounts.

For a DEVELOPMENT database only. Safe by default:
* DRY RUN unless ``--apply``; the target must be passed with ``--database-url`` (never read from .env) and a
  non-SQLite target also needs ``--confirm-non-sqlite``. Take a backup first (see the printed reminder).
* Every foreign key that points at ``users`` is discovered from the database itself. A user is HARD-DELETED only
  when no business-history table references it (attendance, visits, DCR, orders, tasks, meetings, approvals,
  leave, tours, notes ...). The account's own identity rows (employee profile, sessions, devices, territory
  and manager assignments, mobile registrations, notifications) are removed with it; audit-log rows are kept
  (their actor column is set to NULL by the database).
* A user that DOES own business history is never deleted: it is soft-deleted instead (``is_deleted`` +
  ``is_active`` false, Registration Code cleared, sessions revoked, assignments ended). It can no longer sign
  in or appear in listings, its history stays intact, and it is reported.
* Everything runs in ONE transaction; any error rolls the whole cleanup back.
* Afterwards ``seed_mock_accounts`` restores the approved 1 Admin + 4 Managers + 10 MRs (MED01..MED15).

Usage:
  python scripts/cleanup_dev_users.py --database-url <url> [--confirm-non-sqlite] [--apply]
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.db  # noqa: E402,F401  (registers every model)
from app.modules.users.models import Role, User  # noqa: E402
from app.modules.users.seed import MOCK_ACCOUNTS, seed_mock_accounts  # noqa: E402

ADMIN_USER_ID = 1  # MED01 / 8238848764, permanent

# Tables whose rows belong to the account itself (not to the business) and go away with a deleted user
IDENTITY_TABLES = {
    "employee_profiles",
    "refresh_tokens",
    "device_registrations",
    "user_territory_assignments",
    "manager_mr_assignments",
    "mobile_registrations",
    "notifications",
}
# Kept as-is: the database clears the actor (ON DELETE SET NULL)
KEEP_TABLES = {"audit_logs", "files"}


def user_fks(conn) -> list[tuple[str, str]]:
    """(table, column) of every foreign key that references users.id, discovered from the database."""
    if conn.dialect.name == "mssql":  # one catalog query; reflecting every table is very slow over a network
        rows = conn.execute(
            text(
                "SELECT OBJECT_NAME(fk.parent_object_id), COL_NAME(fkc.parent_object_id, fkc.parent_column_id) "
                "FROM sys.foreign_keys fk JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id "
                "WHERE fk.referenced_object_id = OBJECT_ID('users')"
            )
        )
        return sorted((t, c) for t, c in rows)
    insp = inspect(conn)
    found = []
    for table in insp.get_table_names():
        for fk in insp.get_foreign_keys(table):
            if fk["referred_table"] == "users" and fk["constrained_columns"]:
                found.append((table, fk["constrained_columns"][0]))
    return sorted(found)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database-url", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--confirm-non-sqlite", action="store_true")
    args = ap.parse_args(argv)

    url = make_url(args.database_url)
    if url.get_backend_name() != "sqlite" and not args.confirm_non_sqlite:
        print("Refusing: non-SQLite target needs --confirm-non-sqlite (and a backup).")
        return 2
    engine = create_engine(args.database_url)
    db = sessionmaker(bind=engine)()
    conn = db.connection()

    fks = user_fks(conn)
    business = [(t, c) for t, c in fks if t not in IDENTITY_TABLES and t not in KEEP_TABLES]

    # business-history references per user (one grouped query per table)
    refs: dict[int, dict[str, int]] = {}
    for table, col in business:
        rows = conn.execute(text(f"SELECT [{col}], COUNT(*) FROM [{table}] WHERE [{col}] IS NOT NULL GROUP BY [{col}]"
                                 if url.get_backend_name() == "mssql"
                                 else f'SELECT "{col}", COUNT(*) FROM "{table}" WHERE "{col}" IS NOT NULL GROUP BY "{col}"'))
        for uid, n in rows:
            refs.setdefault(uid, {})[f"{table}.{col}"] = n

    # the approved accounts are kept as they are (matched by their approved e-mail), so re-runs keep their ids
    approved_emails = {a["email"] for a in MOCK_ACCOUNTS}
    users = (
        db.query(User)
        .filter(User.id != ADMIN_USER_ID, User.email.not_in(approved_emails))
        .order_by(User.id)
        .all()
    )
    to_delete = [u for u in users if not refs.get(u.id)]
    to_retire = [u for u in users if refs.get(u.id)]
    before = {
        "users": db.query(User).count(),
        "active": db.query(User).filter(User.is_active == True, User.is_deleted == False).count(),
    }

    print(f"Target: {url.get_backend_name()} (dry run: {not args.apply})")
    print(f"Users before: {before['users']} ({before['active']} active). Admin id {ADMIN_USER_ID} and any already-approved mock account are kept.")
    print(f"Hard delete (no business history): {len(to_delete)}")
    for u in to_delete:
        print(f"  DELETE  id {u.id:<4} {u.full_name}")
    print(f"Soft-delete instead (owns business history): {len(to_retire)}")
    for u in to_retire:
        top = ", ".join(f"{k}={v}" for k, v in sorted(refs[u.id].items(), key=lambda kv: -kv[1])[:3])
        print(f"  RETIRE  id {u.id:<4} {u.full_name:<32} {sum(refs[u.id].values()):>4} history rows ({top})")

    ids = [u.id for u in to_delete]
    if ids:
        id_list = ",".join(str(i) for i in ids)
        # identity rows first (FKs are NO ACTION for most), then the users
        for table, col in fks:
            if table in IDENTITY_TABLES:
                db.execute(text(f"DELETE FROM {table} WHERE {col} IN ({id_list})"))
        db.execute(text(f"DELETE FROM users WHERE id IN ({id_list})"))

    # bulk statements (a handful of round trips; row-by-row ORM updates exhaust a small SQL Server)
    now = datetime.now(UTC).replace(tzinfo=None)
    retire_ids = [u.id for u in to_retire]
    if retire_ids:
        rid = ",".join(str(i) for i in retire_ids)
        p = {"t": True, "f": False, "now": now}
        db.execute(text(f"UPDATE users SET is_deleted = :t, is_active = :f, updated_at = :now WHERE id IN ({rid})"), p)
        db.execute(text(f"UPDATE users SET registration_code = NULL WHERE id IN ({rid})"))
        db.execute(text(f"UPDATE employee_profiles SET login_enabled = :f WHERE user_id IN ({rid})"), p)
        db.execute(text(f"UPDATE refresh_tokens SET is_revoked = :t WHERE user_id IN ({rid}) AND is_revoked = :f"), p)
        db.execute(
            text(
                f"UPDATE manager_mr_assignments SET unassigned_at = :now WHERE unassigned_at IS NULL "
                f"AND (mr_id IN ({rid}) OR manager_id IN ({rid}))"
            ),
            p,
        )
        db.expire_all()
    db.flush()

    stats = seed_mock_accounts(db, commit=False)
    db.flush()

    # ---- verification inside the transaction
    roles = dict(
        db.query(Role.code, func.count(User.id)).join(User, User.role_id == Role.id)
        .filter(User.is_deleted == False, User.is_active == True).group_by(Role.code).all()
    )
    live = db.query(User).filter(User.is_deleted == False).count()
    orphan_profiles = conn.execute(text("SELECT COUNT(*) FROM employee_profiles WHERE user_id NOT IN (SELECT id FROM users)")).scalar()
    bad_assign = conn.execute(text(
        "SELECT COUNT(*) FROM manager_mr_assignments a WHERE a.unassigned_at IS NULL AND "
        "(a.mr_id NOT IN (SELECT id FROM users WHERE is_deleted = :f AND is_active = :t) OR "
        "a.manager_id NOT IN (SELECT id FROM users WHERE is_deleted = :f AND is_active = :t))"
    ), {"t": True, "f": False}).scalar()
    print(f"Seed: {stats}")
    print(f"After: live users {live}, active by role {roles}, orphan profiles {orphan_profiles}, invalid active assignments {bad_assign}")
    if live != 15 or orphan_profiles or bad_assign or roles != {"ADMIN": 1, "MANAGER": 4, "MR": 10}:
        print("Verification FAILED - rolling back")
        db.rollback()
        return 1
    if args.apply:
        db.commit()
        print("APPLIED")
    else:
        db.rollback()
        print("DRY RUN - nothing written. Re-run with --apply (after a backup) to perform it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
