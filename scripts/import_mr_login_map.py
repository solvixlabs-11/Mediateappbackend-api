"""Map MR Registration Codes + mobile numbers (from the MR Buddy export) onto existing employees.

Safe by default:
* DRY RUN unless ``--apply`` is given; with ``--apply`` everything is written in ONE transaction.
* The target database must be passed explicitly with ``--database-url`` (never read from .env).
  Any non-SQLite target additionally needs ``--confirm-non-sqlite`` (owner approval required).
* Never deletes, never changes IDs, names, roles, manager assignments or other profile fields.
  It only sets ``users.registration_code`` (and the user's phone when it is EMPTY), and with
  ``--create-missing`` creates new MR accounts for codes with no matching employee.
* Uncertain matches are never merged: they are listed for manual review.
* Re-running is idempotent: rows already mapped are reported as ALREADY_MAPPED and left alone.

Every role (Admin, Manager, MR) signs in with Registration Code + mobile, so rows are matched onto an
existing employee of ANY role; roles are never changed. ``--audit`` needs no CSV: it lists every active
Admin/Manager/MR that still has no valid, unique code + mobile (they cannot sign in until fixed).
Mobile numbers for Admins/Managers must come from an authorised source - this tool never guesses them.

Input CSV columns: ``reg_code,name,mobile`` (other columns are ignored).

Matching, per row:
  1. an employee already holding this Registration Code;
  2. otherwise exactly one active employee whose phone is this mobile;
  3. otherwise a same-name employee is reported as POSSIBLE_MATCH for review (never auto-mapped);
  4. otherwise NO_MATCH (created only with --create-missing).

Mobile numbers are masked (last 4 digits) on screen; ``--report`` writes the full detail to a local CSV.

Usage:
  python scripts/import_mr_login_map.py --csv ../import-data/mr_login_map.csv --database-url sqlite:///copy.db
  python scripts/import_mr_login_map.py ... --apply [--create-missing] [--skip-codes MED01] [--report out.csv]
"""

from __future__ import annotations

import argparse
import csv
import re
import secrets
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.db  # noqa: E402,F401  (registers every model)
from app.common.validators import mobile_match_key, normalize_reg_code  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.modules.users.models import EmployeeProfile, Role, User  # noqa: E402

# Outcomes
ALREADY_MAPPED = "ALREADY_MAPPED"
MAP_EXISTING = "MAP_EXISTING"  # code assigned to an employee matched by mobile
FILL_MOBILE = "FILL_MOBILE"  # employee holds the code but has no phone yet
CREATE = "CREATE"
NO_MATCH = "NO_MATCH"
SKIPPED = "SKIPPED"
REVIEW = "REVIEW"
WRITES = {MAP_EXISTING, FILL_MOBILE, CREATE}


@dataclass
class Row:
    line: int
    raw_code: str
    name: str
    raw_mobile: str
    code: str | None = None
    mobile: str | None = None
    outcome: str = ""
    user_id: int | None = None
    reasons: list[str] = field(default_factory=list)


def name_key(value: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def mask(mobile: str | None) -> str:
    return f"******{mobile[-4:]}" if mobile else "-"


def read_rows(path: Path) -> list[Row]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower(): c for c in reader.fieldnames or []}
        missing = {"reg_code", "name", "mobile"} - cols.keys()
        if missing:
            raise SystemExit(f"CSV is missing column(s): {', '.join(sorted(missing))}")
        return [
            Row(
                line=i,
                raw_code=(r.get(cols["reg_code"]) or "").strip(),
                name=(r.get(cols["name"]) or "").strip(),
                raw_mobile=(r.get(cols["mobile"]) or "").strip(),
            )
            for i, r in enumerate(reader, start=2)
        ]


def validate_file(rows: list[Row], skip_codes: set[str]) -> None:
    """Format checks and duplicates inside the file itself."""
    for row in rows:
        try:
            row.code = normalize_reg_code(row.raw_code)
        except ValueError:
            row.code = None
        row.mobile = mobile_match_key(row.raw_mobile)
        if not row.code:
            row.outcome, row.reasons = REVIEW, [f"invalid or missing registration code '{row.raw_code}'"]
        elif not row.mobile:
            row.outcome, row.reasons = REVIEW, ["invalid or missing 10-digit mobile number"]
        elif not row.name:
            row.outcome, row.reasons = REVIEW, ["missing name"]
        elif row.code in skip_codes:
            row.outcome, row.reasons = SKIPPED, ["excluded with --skip-codes"]

    for attr, label in (("code", "registration code"), ("mobile", "mobile number")):
        counts = Counter(getattr(r, attr) for r in rows if getattr(r, attr))
        for row in rows:
            value = getattr(row, attr)
            if value and counts[value] > 1 and row.outcome not in (REVIEW,):
                row.outcome = REVIEW
                row.reasons.append(f"{label} appears {counts[value]} times in the file")


def plan(db: Session, rows: list[Row], create_missing: bool) -> None:
    users = db.query(User).filter(User.is_deleted == False).all()  # noqa: E712
    by_code: dict[str, list[User]] = defaultdict(list)
    by_mobile: dict[str, list[User]] = defaultdict(list)
    by_name: dict[str, list[User]] = defaultdict(list)
    for u in users:
        raw = u.employee_profile.reg_code if u.employee_profile else None
        try:
            canonical = normalize_reg_code(raw)
        except ValueError:
            canonical = None
        if canonical:
            by_code[canonical].append(u)
        key = mobile_match_key(u.phone)
        if key and u.is_active:
            by_mobile[key].append(u)
        by_name[name_key(u.full_name)].append(u)

    claimed: dict[int, str] = {}  # user_id -> code planned in this run
    for row in rows:
        if row.outcome:
            continue
        assert row.code and row.mobile
        holders = by_code.get(row.code, [])
        if len(holders) > 1:
            row.outcome = REVIEW
            row.reasons.append(f"code already held by {len(holders)} employees in the database")
            continue
        if holders:
            user = holders[0]
            row.user_id = user.id
            stored = mobile_match_key(user.phone)
            problems = []
            if stored and stored != row.mobile:
                problems.append("database mobile differs from the file (not overwritten)")
            if name_key(user.full_name) != name_key(row.name):
                problems.append(f"name differs: database '{user.full_name}'")
            others = [u for u in by_mobile.get(row.mobile, []) if u.id != user.id]
            if others:
                problems.append(f"mobile already used by employee id(s) {[u.id for u in others]}")
            if problems:
                row.outcome, row.reasons = REVIEW, problems
            elif not stored:
                row.outcome = FILL_MOBILE
            else:
                row.outcome = ALREADY_MAPPED
            continue

        mobile_holders = by_mobile.get(row.mobile, [])
        if len(mobile_holders) > 1:
            row.outcome = REVIEW
            row.reasons.append(f"mobile shared by employee ids {[u.id for u in mobile_holders]}")
            continue
        if mobile_holders:
            user = mobile_holders[0]
            row.user_id = user.id
            problems = []
            current = user.employee_profile.reg_code if user.employee_profile else None
            if current:
                problems.append(f"employee already has code {current}")
            if name_key(user.full_name) != name_key(row.name):
                problems.append(f"name differs: database '{user.full_name}'")
            if user.id in claimed:
                problems.append(f"employee also matched by {claimed[user.id]} in this file")
            if problems:
                row.outcome, row.reasons = REVIEW, problems
            else:
                row.outcome = MAP_EXISTING
                claimed[user.id] = row.code
            continue

        same_name = by_name.get(name_key(row.name), [])
        if same_name:
            row.outcome = REVIEW
            row.reasons.append(
                f"POSSIBLE_MATCH by name only: employee id(s) {[u.id for u in same_name]} (mobile differs)"
            )
            continue
        row.outcome = CREATE if create_missing else NO_MATCH
        if not create_missing:
            row.reasons.append("no employee with this code or mobile (use --create-missing to create)")


def apply(db: Session, rows: list[Row]) -> None:
    mr_role = db.query(Role).filter(Role.code == "MR").one()
    for row in rows:
        if row.outcome == MAP_EXISTING:
            user = db.get(User, row.user_id)
            user.registration_code = row.code
            if user.employee_profile is None:
                db.add(EmployeeProfile(user_id=user.id))
        elif row.outcome == FILL_MOBILE:
            user = db.get(User, row.user_id)
            user.phone = row.mobile
        elif row.outcome == CREATE:
            email = f"{row.code.lower()}@mediate.com"
            if db.query(User).filter(User.email == email).first():
                row.outcome = REVIEW
                row.reasons.append(f"cannot create: email {email} already exists")
                continue
            user = User(
                email=email,
                full_name=row.name.title(),
                phone=row.mobile,
                hashed_password=hash_password(secrets.token_urlsafe(32)),  # MRs never use a password
                role_id=mr_role.id,
                is_active=True,
                force_password_change=False,
            )
            db.add(user)
            db.flush()
            user.registration_code = row.code
            db.add(EmployeeProfile(user_id=user.id))
            row.user_id = user.id
        db.flush()


def audit(database_url: str) -> int:
    """Read-only: every active Admin/Manager/MR and whether they can sign in (mobiles masked)."""
    engine = create_engine(database_url)
    db = sessionmaker(bind=engine)()
    try:
        users = (
            db.query(User).filter(User.is_deleted == False, User.is_active == True).all()  # noqa: E712
        )
        mobiles: dict[str, list[int]] = defaultdict(list)
        codes: dict[str, list[int]] = defaultdict(list)
        for u in users:
            key = mobile_match_key(u.phone)
            if key:
                mobiles[key].append(u.id)
            raw = u.employee_profile.reg_code if u.employee_profile else None
            try:
                code = normalize_reg_code(raw)
            except ValueError:
                code = None
            if code:
                codes[code].append(u.id)
        print(f"Sign-in mapping audit - Target: {describe_target(database_url)}   Active users: {len(users)}")
        by_role: Counter[str] = Counter()
        bad: Counter[str] = Counter()
        for u in sorted(users, key=lambda x: ((x.role.code if x.role else "~"), x.id)):
            role = u.role.code if u.role else "NO_ROLE"
            by_role[role] += 1
            raw = u.employee_profile.reg_code if u.employee_profile else None
            try:
                code = normalize_reg_code(raw)
            except ValueError:
                code = None
            key = mobile_match_key(u.phone)
            problems = []
            if role == "NO_ROLE":
                problems.append("no role")
            if not code:
                problems.append("no valid registration code")
            elif len(codes[code]) > 1:
                problems.append("registration code shared")
            if not key:
                problems.append("no valid 10-digit mobile")
            elif len(mobiles[key]) > 1:
                problems.append("mobile shared")
            if u.employee_profile is not None and u.employee_profile.login_enabled is False:
                problems.append("sign-in disabled by admin")
            if problems:
                bad[role] += 1
                print(f"  {role:<8} id {u.id:<5} {u.full_name[:30]:<30} {code or '-':<8} {mask(key):<10} {'; '.join(problems)}")
        for role, n in sorted(by_role.items()):
            print(f"{role}: {n} active, {n - bad[role]} can sign in, {bad[role]} cannot until fixed")
    finally:
        db.close()
        engine.dispose()
    return 0


def describe_target(url: str) -> str:
    u = make_url(url)
    return f"{u.get_backend_name()}://{u.host or ''}{('/' + u.database) if u.database else ''}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", type=Path, help="reg_code,name,mobile file (not needed with --audit)")
    ap.add_argument("--audit", action="store_true", help="read-only: list active users without a valid sign-in mapping")
    ap.add_argument("--database-url", required=True, help="explicit target; never taken from .env")
    ap.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    ap.add_argument("--create-missing", action="store_true", help="create MR accounts for unmatched codes")
    ap.add_argument("--skip-codes", default="", help="comma-separated codes to leave out, e.g. MED01")
    ap.add_argument("--report", type=Path, help="write full per-row detail (includes mobiles) to this CSV")
    ap.add_argument("--confirm-non-sqlite", action="store_true", help="required for SQL Server targets")
    args = ap.parse_args(argv)

    if make_url(args.database_url).get_backend_name() != "sqlite" and not args.confirm_non_sqlite:
        print("Refusing a non-SQLite target without --confirm-non-sqlite (needs owner approval).")
        return 2

    if args.audit:
        return audit(args.database_url)
    if not args.csv:
        ap.error("--csv is required unless --audit is given")

    skip = {c for c in (normalize_reg_code(x) for x in args.skip_codes.split(",") if x.strip()) if c}
    rows = read_rows(args.csv)
    validate_file(rows, skip)

    engine = create_engine(args.database_url)
    db = sessionmaker(bind=engine)()
    try:
        plan(db, rows, args.create_missing)
        if args.apply:
            apply(db, rows)
            db.commit()
        else:
            db.rollback()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
        engine.dispose()

    mode = "APPLIED" if args.apply else "DRY RUN (nothing written)"
    print(f"MR login mapping import - {mode}")
    print(f"Target: {describe_target(args.database_url)}   File: {args.csv.name}   Rows: {len(rows)}")
    for row in sorted(rows, key=lambda r: (r.outcome, r.line)):
        detail = "; ".join(row.reasons)
        print(
            f"  line {row.line:>3}  {row.code or row.raw_code:<8} {row.name[:28]:<28} "
            f"{mask(row.mobile):<10} {row.outcome:<14} {('user ' + str(row.user_id)) if row.user_id else '':<10} {detail}"
        )
    counts = Counter(r.outcome for r in rows)
    print("Summary: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(f"Changes {'written' if args.apply else 'that would be written'}: {sum(counts[k] for k in WRITES)}")

    if args.report:
        with args.report.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["line", "reg_code", "name", "mobile", "outcome", "user_id", "reasons"])
            for r in rows:
                w.writerow([r.line, r.code or r.raw_code, r.name, r.mobile or r.raw_mobile, r.outcome,
                            r.user_id or "", "; ".join(r.reasons)])
        print(f"Full report: {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
