"""The development seed produces exactly the approved mock accounts and is safe to run repeatedly."""

from sqlalchemy import create_engine, func
from sqlalchemy.orm import sessionmaker

import app.db  # noqa: F401
from app.common.validators import mobile_match_key
from app.db.base import Base
from app.modules.users.models import EmployeeProfile, ManagerMRAssignment, Role, User
from app.modules.users.seed import MOCK_ACCOUNTS, seed_database


def _fresh_session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine)()


def test_seed_creates_exactly_the_approved_accounts_and_is_idempotent():
    db = _fresh_session()
    seed_database(db)
    first = db.query(User).count()
    seed_database(db)
    seed_database(db)
    assert db.query(User).count() == first == 15

    by_role = dict(db.query(Role.code, func.count(User.id)).join(User, User.role_id == Role.id).group_by(Role.code))
    assert by_role == {"ADMIN": 1, "MANAGER": 4, "MR": 10}

    rows = (
        db.query(User, EmployeeProfile).join(EmployeeProfile, EmployeeProfile.user_id == User.id).all()
    )
    codes = [p.reg_code for _, p in rows]
    assert len(set(codes)) == 15 and all(c.startswith("MED") for c in codes)
    assert len({mobile_match_key(u.phone) for u, _ in rows}) == 15
    assert all(u.is_active and p.login_enabled for u, p in rows)

    admin = next(u for u, p in rows if p.reg_code == "MED01")
    assert (admin.phone, admin.full_name, admin.role.code) == ("8238848764", "System Administrator", "ADMIN")

    active = db.query(ManagerMRAssignment).filter(ManagerMRAssignment.unassigned_at.is_(None)).all()
    assert len(active) == 10 and len({a.mr_id for a in active}) == 10
    assert {a.manager_id for a in active} == {u.id for u, p in rows if p.reg_code in {"MED02", "MED03", "MED04", "MED05"}}
    assert len(MOCK_ACCOUNTS) == 15


def test_seed_repairs_drift_without_duplicating():
    db = _fresh_session()
    seed_database(db)
    mr = db.query(User).filter(User.full_name == "Test MR 01").one()
    mr.is_active = False
    mr.phone = "1111111111"
    db.commit()
    seed_database(db)
    db.refresh(mr)
    assert mr.is_active and mr.phone == "7100000101" and db.query(User).count() == 15


def test_registration_code_is_a_unique_column_on_users():
    import pytest
    from sqlalchemy.exc import IntegrityError

    db = _fresh_session()
    seed_database(db)
    codes = {c for (c,) in db.query(User.registration_code).filter(User.registration_code.isnot(None))}
    assert codes == {f"MED{n:02d}" for n in range(1, 16)}

    a, b = db.query(User).filter(User.registration_code.in_(["MED06", "MED07"])).all()
    b.registration_code = a.registration_code  # the database refuses a second holder of the same code
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()
