"""Visits are tagged with the Monthly Tour Plan (plan day, customer area, on/off plan) without being blocked.

Columns added by migration ``x8f9a0b1c2d3``. Tagging runs for every MR / Manager visit whether or not
``tour_plan.enforcement`` is on; only enforcement refuses visits.
"""

# ruff: noqa: F811
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

import sqlalchemy as sa
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.dcr.models import DcrVisit
from app.modules.tourplan.models import TpPlanEntry
from seed import seed_report_definitions
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, _visit, team  # noqa: F401
from tests.test_tour_plan_v2 import API, _areas, _customer, _entry, _give, _plan_today

ROOT = Path(__file__).resolve().parents[1]


def _tags(visit_id: int) -> tuple:
    with TestingSessionLocal() as db:
        v = db.get(DcrVisit, visit_id)
        return v.plan_entry_id, v.visit_area_id, v.is_off_plan, v.off_plan_reason


def _record(client: TestClient, headers: dict, cid: int, ctype: str = "DOCTOR") -> int:
    res = _visit(client, headers, ctype, cid)
    assert res.status_code in (200, 201), res.text
    return int(res.json()["id"])


def _todays_entry_id(plan_id: int) -> int:
    with TestingSessionLocal() as db:
        return db.query(TpPlanEntry.id).filter_by(plan_id=plan_id, work_date=ist_today()).scalar()


def test_visit_without_a_plan_is_recorded_and_tagged_off_plan(client: TestClient, team: Team) -> None:
    (a1,) = _areas(1)
    _give(client, team.admin, team.id_a, a1)
    cid = _customer(client, team.mr_a, a1)
    vid = _record(client, team.mr_a, cid)  # enforcement is OFF: the visit is accepted
    assert _tags(vid) == (None, a1, True, "NO_APPROVED_PLAN")


def test_visits_on_an_approved_day_are_tagged_on_or_off_plan(client: TestClient, team: Team) -> None:
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    in_area, other_area, no_area = (_customer(client, team.mr_a, a1), _customer(client, team.mr_a, a2),
                                    _customer(client, team.mr_a, None))
    plan_id = _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    entry_id = _todays_entry_id(plan_id)

    assert _tags(_record(client, team.mr_a, in_area)) == (entry_id, a1, False, None)
    assert _tags(_record(client, team.mr_a, other_area)) == (entry_id, a2, True, "TOUR_AREA_MISMATCH")
    assert _tags(_record(client, team.mr_a, no_area)) == (entry_id, None, True, "CUSTOMER_AREA_MISSING")


def test_admin_visits_are_not_evaluated(client: TestClient, team: Team) -> None:
    (a1,) = _areas(1)
    cid = _customer(client, team.admin, a1)
    res = _visit(client, team.admin, "DOCTOR", cid)
    if res.status_code in (200, 201):  # Admin may record visits; they are never judged against a plan
        assert _tags(int(res.json()["id"]))[2:] == (None, None)


def test_tour_plan_report_counts_visits_and_off_plan_visits(
    client: TestClient, team: Team, db_session: Session
) -> None:
    seed_report_definitions.run(db_session)
    db_session.commit()
    a1, a2 = _areas(2)
    _give(client, team.admin, team.id_a, a1, a2)
    _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    _record(client, team.mr_a, _customer(client, team.mr_a, a1))
    _record(client, team.mr_a, _customer(client, team.mr_a, a2))
    today = ist_today().isoformat()
    res = client.post("/api/v1/reports/tour_plan_report/run", headers=team.mr_a,
                      json={"filters": {"date_range": {"from": today, "to": today}}, "page": 1, "page_size": 50})
    assert res.status_code == 200, res.text
    (row,) = res.json()["rows"]
    assert (row["visits"], row["off_plan_visits"]) == (2, 1)


def test_dropping_a_plan_date_keeps_the_visit_and_clears_its_link(client: TestClient, team: Team) -> None:
    (a1,) = _areas(1)
    _give(client, team.admin, team.id_a, a1)
    today = ist_today()
    other = today + dt.timedelta(days=1) if (today + dt.timedelta(days=1)).month == today.month else today - dt.timedelta(days=1)
    plan_id = _plan_today(client, team, team.mr_a, team.id_a, _entry("", a1), team.mgr_a)
    vid = _record(client, team.mr_a, _customer(client, team.mr_a, a1))
    assert _tags(vid)[0] == _todays_entry_id(plan_id)

    assert client.post(f"{API}/{plan_id}/reopen", headers=team.admin, json={"remarks": "replan the month"}).status_code == 200
    put = client.put(f"{API}/admin/{team.id_a}/{today.year}/{today.month}", headers=team.admin,
                     json={"entries": [_entry(other.isoformat(), a1)], "remarks": "moved"})
    assert put.status_code == 200, put.text  # the foreign key does not block removing today's date
    assert _tags(vid) == (None, a1, False, None)  # visit kept, history of its verdict kept, link cleared


def test_migration_adds_nullable_columns_without_touching_existing_visits(tmp_path: Path) -> None:
    """Upgrade a populated scratch database from the previous head: existing visits keep NULL tags."""
    url = f"sqlite:///{(tmp_path / 'step.db').as_posix()}"
    env = {**os.environ, "ENVIRONMENT": "development", "DATABASE_URL": url}

    def alembic(*args: str) -> None:
        res = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=300)
        assert res.returncode == 0, res.stderr[-2000:]

    alembic("upgrade", "w7e8f9a0b1c2")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO roles (id, name, code, is_active, is_deleted, row_version, created_at, updated_at) "
                "VALUES (1, 'MR', 'MR', 1, 0, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
            conn.execute(sa.text(
                "INSERT INTO users (id, email, hashed_password, full_name, role_id, is_active, is_deleted, row_version, "
                "force_password_change, failed_login_attempts, created_at, updated_at) "
                "VALUES (1, 'x@example.test', 'x', 'X', 1, 1, 0, 1, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
            # an old visit: fill every NOT NULL column the migrated table has, whatever it is
            values = {"id": 1, "user_id": 1, "dcr_date": "2026-12-01", "customer_type": "DOCTOR"}
            filler = {"INTEGER": 0, "BIGINT": 0, "BOOLEAN": 0, "FLOAT": 0.0, "DATE": "2026-12-01",
                      "DATETIME": "2026-12-01 10:00:00"}
            for col in sa.inspect(conn).get_columns("dcr_visits"):
                if not col["nullable"] and col["name"] not in values and col.get("default") is None:
                    values[col["name"]] = filler.get(str(col["type"]).split("(")[0], "X")
            names = ", ".join(values)
            conn.execute(sa.text(f"INSERT INTO dcr_visits ({names}) VALUES ({', '.join(':' + k for k in values)})"),
                         values)
        alembic("upgrade", "head")
        alembic("upgrade", "head")  # re-running is a no-op
        with engine.connect() as conn:
            row = conn.execute(sa.text(
                "SELECT plan_entry_id, visit_area_id, is_off_plan, off_plan_reason FROM dcr_visits")).one()
        assert tuple(row) == (None, None, None, None)
        alembic("downgrade", "w7e8f9a0b1c2")
        with engine.connect() as conn:
            cols = {c["name"] for c in sa.inspect(conn).get_columns("dcr_visits")}
            assert "is_off_plan" not in cols
            assert conn.execute(sa.text("SELECT COUNT(*) FROM dcr_visits")).scalar() == 1
    finally:
        engine.dispose()
