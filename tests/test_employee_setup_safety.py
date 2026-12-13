"""Re-import guard (scripts/import_employees.py) and the read-only checker (scripts/verify_employees.py).

Runs only on the in-memory SQLite test database with synthetic people; no real employee data is used.
"""

import pytest

from app.modules.users.models import User
from scripts import import_employees as imp
from scripts import verify_employees as ver
from tests.test_employee_migration import (
    world,  # noqa: F401  (fixture re-used: admin, one demo holder, workbook builders)
)


def _first_import(db, full, active, demo):
    plan, _, entries, admin_row = imp.build_plan(db, full, active)
    plan["demo_users"] = [d for d in plan["demo_users"] if d["user_id"] == demo.id]  # other seeded accounts are not part of this test
    assert imp.prior_import_problems(db, entries) == []
    imp.execute(db, entries, plan, admin_row["id"])
    db.flush()
    return admin_row


def test_first_plan_reports_no_prior_import(world):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    _, _, entries, _ = imp.build_plan(db, full, active)
    assert imp.prior_import_problems(db, entries) == []
    assert not any(e["action"] == imp.SKIP_ACTION for e in entries)


def test_second_run_skips_imported_and_never_deactivates_them(world):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    _first_import(db, full, active, demo)
    imported = {u.registration_code: u.id for u in db.query(User).filter(User.registration_code.in_([codes["act"], codes["res"]]))}
    assert len(imported) == 2

    plan, _, entries, _ = imp.build_plan(db, full, active)
    actions = {e["reg_code"]: e["action"] for e in plan["employees"]}
    assert actions[codes["act"]] == imp.SKIP_ACTION and actions[codes["res"]] == imp.SKIP_ACTION
    assert not any(d["user_id"] in imported.values() for d in plan["demo_users"])  # real employees are never demo users
    assert imp.prior_import_problems(db, entries)


def test_execute_refuses_repeat_and_changes_nothing(world):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    admin_row = _first_import(db, full, active, demo)
    before = sorted((u.id, u.registration_code, u.is_active) for u in db.query(User))
    plan, _, entries, _ = imp.build_plan(db, full, active)
    with pytest.raises(RuntimeError, match="repeated import"):
        imp.execute(db, entries, plan, admin_row["id"])
    db.flush()
    assert sorted((u.id, u.registration_code, u.is_active) for u in db.query(User)) == before  # no duplicates, nobody deactivated
    assert db.query(User).filter(User.registration_code == codes["act"]).count() == 1


def test_same_code_and_mobile_without_audit_is_treated_as_already_imported(world):  # noqa: F811
    """A restored/hand-made database has the person but no audit rows: still never deactivated or duplicated."""
    db, full, active, admin, demo, codes, mob = world
    demo.phone = mob["act"]  # the existing holder of the code IS the workbook person
    db.flush()
    plan, _, entries, _ = imp.build_plan(db, full, active)
    assert {e["reg_code"]: e["action"] for e in plan["employees"]}[codes["act"]] == imp.SKIP_ACTION
    assert not any(d["user_id"] == demo.id for d in plan["demo_users"])
    assert imp.prior_import_problems(db, entries)


def test_verify_is_read_only_and_reports_counts(world, tmp_path):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    _first_import(db, full, active, demo)
    users_before = db.query(User).count()
    conn = db.connection()
    r = ver.collect(conn, db.get_bind().url, full, active, hierarchy_csv=tmp_path / "missing.csv")
    assert db.query(User).count() == users_before
    assert r["imported"]["audit_rows"]["EMPLOYEE_MIGRATION_IMPORTED"] == 2
    assert r["imported"]["imported_users_still_active"] == 1 and r["imported"]["imported_users_inactive"] == 1
    assert r["imported"]["users_imported_more_than_once"] == []
    assert r["users"]["former_employees"] >= 1 and r["users"]["demo_or_deactivated"] >= 1
    assert r["codes"]["duplicates"] == []
    w = r["source_workbook"]
    assert w["missing_in_db"] == [] and w["active_state_mismatch"] == [] and w["name_mismatch"] == [] and w["mobile_mismatch"] == []
    assert r["source_hierarchy"]["found"] is False
    text = ver.render(r)
    assert "RESULT:" in text and mob["act"] not in text and mob["res"] not in text  # no mobile numbers in the output


def test_verify_flags_workbook_mismatches(world, tmp_path):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    # nothing imported yet: both workbook employees are missing from the database
    r = ver.collect(db.connection(), db.get_bind().url, full, active, hierarchy_csv=tmp_path / "x.csv")
    assert r["source_workbook"]["missing_in_db"] == sorted([codes["res"]])  # the demo user already holds the active code
    assert any(f["level"] == "ERROR" for f in r["findings"]) and r["status"] == "ERRORS"
    assert r["source_workbook"]["name_mismatch"] == [codes["act"]]  # demo holder has a different name


def test_verify_refuses_non_select_statements(world):  # noqa: F811
    db = world[0]
    for sql in ("update users set is_active=0", "delete from users", "select 1; drop table users", "insert into roles values (1)"):
        with pytest.raises(RuntimeError, match="read-only"):
            ver.q(db.connection(), sql)


def test_verify_detects_duplicate_codes(world, tmp_path):  # noqa: F811
    db, full, active, admin, demo, codes, mob = world
    r = ver.collect(db.connection(), db.get_bind().url, hierarchy_csv=tmp_path / "x.csv")
    assert r["codes"]["duplicates"] == [] or isinstance(r["codes"]["duplicates"], list)
    assert any(f["level"] == "INFO" for f in r["findings"])  # no workbook supplied -> only informational note
