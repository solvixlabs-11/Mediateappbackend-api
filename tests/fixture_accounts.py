"""Accounts that exist ONLY inside the throw-away test databases.

The development seed (``app.modules.users.seed``) creates just the approved mock accounts. The test-suite
needs its own well-known fixtures (``admin@`` / ``manager@`` / ``mr@`` ...), which are created here and never
reach a development or production database. There is no password: ``tests.auth_helpers.sign_in`` signs in with
the account's Registration Code + mobile like the real clients.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User

TEST_ACCOUNTS = [
    ("admin@mediatehealthcare.com", "MED990", "System Administrator", "+919876543210", "ADMIN"),
    ("manager@mediatehealthcare.com", "MED991", "Regional Manager Demo", "+919876543211", "MANAGER"),
    ("mr@mediatehealthcare.com", "MED900", "Field MR Demo", "+919876543212", "MR"),
    ("mr2@mediatehealthcare.com", "MED901", "Second Field MR", "+919876543213", "MR"),
]


def seed_test_accounts(db: Session) -> None:
    roles = {r.code: r for r in db.query(Role).all()}
    users: dict[str, User] = {}
    for email, code, name, phone, role in TEST_ACCOUNTS:
        user = db.query(User).filter(User.email == email).first()
        if user is None:
            user = User(
                email=email,
                full_name=name,
                phone=phone,
                hashed_password=hash_password("unused-test-password"),
                role_id=roles[role].id,
                is_active=True,
                force_password_change=False,
            )
            db.add(user)
            db.flush()
        if not user.registration_code:
            user.registration_code = code
        if db.query(EmployeeProfile).filter_by(user_id=user.id).first() is None:
            db.add(EmployeeProfile(user_id=user.id))
        users.setdefault(role, user)
    exists = (
        db.query(ManagerMRAssignment)
        .filter(ManagerMRAssignment.manager_id == users["MANAGER"].id, ManagerMRAssignment.mr_id == users["MR"].id)
        .first()
    )
    if not exists:
        db.add(ManagerMRAssignment(manager_id=users["MANAGER"].id, mr_id=users["MR"].id))
    db.commit()
