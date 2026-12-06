"""Prepare the fixed Admin sign-in and mock Manager / MR accounts on an ISOLATED database.

Safe by default:
* DRY RUN unless ``--apply``; the target is passed explicitly with ``--database-url`` (never read from .env).
* Non-SQLite targets are refused unless ``--confirm-non-sqlite`` (needs the owner's approval).
* ``--admin-only`` touches nothing but the Admin's Registration Code + mobile (the only part that is ever
  meant for a real database). Mock accounts are created only without that flag and are named "Test ...".
* Nothing is deleted. If MED01 or the Admin mobile already belongs to someone else, it stops and reports.

Fixed Admin: MED01 / 8238848764. Mock accounts get codes MED02.. and test mobiles 70001 00001.. that are
checked against every existing user first.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import app.db  # noqa: E402,F401
from app.common.validators import (  # noqa: E402
    mobile_match_key,
    normalize_reg_code,
    reg_code_number,
)
from app.core.security import hash_password  # noqa: E402
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User  # noqa: E402

ADMIN_CODE = "MED01"
ADMIN_MOBILE = "8238848764"
TEST_MOBILE_BASE = 7000100000


def mask(m: str | None) -> str:
    return "******" + (m or "")[-4:]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database-url", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--admin-only", action="store_true", help="only map the fixed Admin (MED01 / 8238848764)")
    ap.add_argument("--managers", type=int, default=2)
    ap.add_argument("--mrs", type=int, default=6)
    ap.add_argument("--confirm-non-sqlite", action="store_true")
    ap.add_argument("--show-credentials", action="store_true", help="print full mobiles of the mock accounts")
    args = ap.parse_args(argv)

    if make_url(args.database_url).get_backend_name() != "sqlite" and not args.confirm_non_sqlite:
        print("Refusing a non-SQLite target without --confirm-non-sqlite (needs owner approval).")
        return 2

    engine = create_engine(args.database_url)
    db = sessionmaker(bind=engine)()
    rows: list[tuple[str, str, str, str]] = []
    try:
        users = db.query(User).filter(User.is_deleted == False).all()  # noqa: E712
        codes = {}
        mobiles: dict[str, list[User]] = {}
        for u in users:
            raw = u.employee_profile.reg_code if u.employee_profile else None
            try:
                c = normalize_reg_code(raw)
            except ValueError:
                c = None
            if c:
                codes.setdefault(c, []).append(u)
            k = mobile_match_key(u.phone)
            if k:
                mobiles.setdefault(k, []).append(u)

        admins = [u for u in users if u.role and u.role.code in ("ADMIN", "ERP ADMIN") and u.is_active]
        if len(admins) != 1:
            print(f"STOP: expected exactly one active Admin, found {len(admins)}. Resolve manually.")
            return 1
        admin = admins[0]
        holder = [u for u in codes.get(ADMIN_CODE, []) if u.id != admin.id]
        taken = [u for u in mobiles.get(ADMIN_MOBILE, []) if u.id != admin.id]
        if holder or taken:
            for u in holder + taken:
                print(f"CONFLICT: user id {u.id} '{u.full_name}' ({u.role.code if u.role else '-'}) already holds "
                      f"{ADMIN_CODE if u in holder else 'the Admin mobile ' + mask(ADMIN_MOBILE)}")
            print("STOP: nothing changed. Resolve the conflict explicitly first.")
            return 1

        print(f"Admin id {admin.id} '{admin.full_name}': code {admin.employee_profile.reg_code if admin.employee_profile else '-'} "
              f"mobile {mask(mobile_match_key(admin.phone))}  ->  {ADMIN_CODE} / {mask(ADMIN_MOBILE)}")
        profile = admin.employee_profile
        if profile is None:
            profile = EmployeeProfile(user_id=admin.id)
            db.add(profile)
        admin.registration_code = ADMIN_CODE
        profile.login_enabled = True
        admin.phone = ADMIN_MOBILE
        admin.is_active = True
        rows.append(("Admin", admin.full_name, ADMIN_CODE, ADMIN_MOBILE))

        if not args.admin_only:
            role = {r.code: r for r in db.query(Role).all()}
            taken_numbers = {reg_code_number(c) or 0 for c in codes} | {1}
            used = set(mobiles) | {ADMIN_MOBILE}
            mobile_no = TEST_MOBILE_BASE

            def new_user(kind: str, n: int) -> User:
                nonlocal mobile_no
                email = f"test.{kind.lower()}{n:02d}@mediatehealthcare.com"
                existing = db.query(User).filter(User.email == email).first()
                if existing:
                    return existing
                while True:
                    mobile_no += 1
                    if str(mobile_no) not in used:
                        break
                used.add(str(mobile_no))
                number = next(n for n in range(2, 10_000) if n not in taken_numbers)  # lowest free: MED02, MED03...
                taken_numbers.add(number)
                code = f"MED{number:02d}"
                user = User(
                    email=email,
                    full_name=f"Test {'Manager' if kind == 'manager' else 'MR'} {n:02d}",
                    phone=str(mobile_no),
                    hashed_password=hash_password(secrets.token_urlsafe(32)),  # nobody signs in with a password
                    role_id=role["MANAGER" if kind == "manager" else "MR"].id,
                    is_active=True,
                    force_password_change=False,
                )
                db.add(user)
                db.flush()
                user.registration_code = code
                db.add(EmployeeProfile(user_id=user.id, login_enabled=True))
                rows.append((("Manager" if kind == "manager" else "MR"), user.full_name, code, str(mobile_no)))
                return user

            managers = [new_user("manager", i) for i in range(1, args.managers + 1)]
            mrs = [new_user("mr", i) for i in range(1, args.mrs + 1)]
            db.flush()
            for i, mr in enumerate(mrs):
                mgr = managers[i * len(managers) // len(mrs)]
                has = db.query(ManagerMRAssignment).filter(
                    ManagerMRAssignment.mr_id == mr.id, ManagerMRAssignment.unassigned_at.is_(None)
                ).first()
                if not has:
                    db.add(ManagerMRAssignment(manager_id=mgr.id, mr_id=mr.id))
                    rows[-len(mrs) + i] = rows[-len(mrs) + i][:1] + (f"{rows[-len(mrs) + i][1]} -> {mgr.full_name}",) + rows[-len(mrs) + i][2:]

        if args.apply:
            db.commit()
        else:
            db.rollback()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
        engine.dispose()

    print(("APPLIED" if args.apply else "DRY RUN (nothing written)") + f" on {make_url(args.database_url).get_backend_name()}")
    print(f"{'Role':<8} {'Name':<48} {'Code':<7} Mobile")
    for role_name, name, code, mobile in rows:
        print(f"{role_name:<8} {name:<48} {code:<7} {mobile if (args.show_credentials or role_name == 'Admin') else mask(mobile)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
