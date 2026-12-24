"""Multi-level reporting (client chart ZBH > RBH > ARBH > BH): view the whole team, decide only for direct reports."""

import itertools
from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.visibility import (
    active_team_mr_ids,
    can_decide_for_user,
    can_view_user,
    is_in_team_subtree,
    resolve_record_scope,
    team_subtree_ids,
    visible_user_ids,
)
from app.modules.dashboard.service import DashboardService
from app.modules.deviations.models import RouteDeviation
from app.modules.deviations.service import DeviationService
from app.modules.users.models import ManagerMRAssignment, Role, User

_n = itertools.count(1)


@pytest.fixture(autouse=True)
def no_commit(db_session: Session, monkeypatch: pytest.MonkeyPatch):
    """Services commit; keep these rows out of the shared test DB."""
    monkeypatch.setattr(db_session, "commit", db_session.flush)


def _user(db: Session, role: str, label: str) -> User:
    n = next(_n)
    r = db.query(Role).filter(Role.code == role).one()
    u = User(email=f"ts{n}.{label}@test.local", full_name=f"TS {label}", phone=f"93{n:08d}", role_id=r.id,
             hashed_password="x", is_active=True)
    db.add(u)
    db.flush()
    return u


def _link(db: Session, manager: User, member: User) -> None:
    db.add(ManagerMRAssignment(manager_id=manager.id, mr_id=member.id))
    db.flush()


@pytest.fixture
def chart(db_session: Session) -> dict[str, User]:
    """ZBH -> RBH -> ARBH -> BH, plus a BH directly under the RBH and an unrelated manager with their own BH."""
    db = db_session
    p = {k: _user(db, "MANAGER" if k in ("zbh", "rbh", "arbh", "other") else "MR", k)
         for k in ("zbh", "rbh", "arbh", "bh", "bh_direct", "other", "other_bh")}
    _link(db, p["zbh"], p["rbh"])
    _link(db, p["rbh"], p["arbh"])
    _link(db, p["arbh"], p["bh"])
    _link(db, p["rbh"], p["bh_direct"])
    _link(db, p["other"], p["other_bh"])
    return p


def test_whole_team_reaches_every_level_but_direct_team_does_not(db_session: Session, chart) -> None:
    db, p = db_session, chart
    ids = lambda *ks: {p[k].id for k in ks}  # noqa: E731
    assert set(team_subtree_ids(db, p["zbh"].id)) == ids("rbh", "arbh", "bh", "bh_direct")
    assert set(team_subtree_ids(db, p["rbh"].id)) == ids("arbh", "bh", "bh_direct")
    assert set(team_subtree_ids(db, p["arbh"].id)) == ids("bh")
    assert team_subtree_ids(db, p["bh"].id) == []
    assert set(active_team_mr_ids(db, p["zbh"].id)) == ids("rbh")  # direct team unchanged
    assert is_in_team_subtree(db, p["zbh"].id, p["bh"].id)
    assert not is_in_team_subtree(db, p["zbh"].id, p["other_bh"].id)


def test_viewing_uses_the_whole_team(db_session: Session, chart) -> None:
    db, p = db_session, chart
    assert can_view_user(db, p["zbh"], p["bh"].id)
    assert not can_view_user(db, p["zbh"], p["other_bh"].id)
    assert not can_view_user(db, p["bh"], p["arbh"].id)  # nobody sees upwards
    assert set(visible_user_ids(db, p["zbh"])) == {p[k].id for k in ("zbh", "rbh", "arbh", "bh", "bh_direct")}
    single, allowed = resolve_record_scope(db, p["zbh"], p["bh"].id)
    assert single == p["bh"].id and allowed is None
    with pytest.raises(HTTPException) as denied:
        resolve_record_scope(db, p["zbh"], p["other_bh"].id)
    assert denied.value.status_code == 403


def test_deciding_stays_with_the_direct_manager(db_session: Session, chart) -> None:
    db, p = db_session, chart
    assert can_decide_for_user(db, p["arbh"], p["bh"].id)
    assert not can_decide_for_user(db, p["zbh"], p["bh"].id)  # can see it, cannot decide it
    assert not can_decide_for_user(db, p["rbh"], p["bh"].id)
    assert can_decide_for_user(db, p["rbh"], p["bh_direct"].id)
    assert not can_decide_for_user(db, p["bh"], p["bh"].id)


def test_a_loop_in_bad_link_data_does_not_hang(db_session: Session) -> None:
    db = db_session
    a, b = _user(db, "MANAGER", "loop_a"), _user(db, "MANAGER", "loop_b")
    _link(db, a, b)
    _link(db, b, a)
    assert team_subtree_ids(db, a.id) == [b.id]


def test_deviation_is_visible_to_senior_but_decided_by_direct_manager(db_session: Session, chart) -> None:
    db, p = db_session, chart
    row = RouteDeviation(user_id=p["bh"].id, deviation_date=date(2027, 1, 5), reason="off route", status="SUBMITTED")
    db.add(row)
    db.flush()
    svc = DeviationService(db)
    assert row.id in {d.id for d in svc.list(p["zbh"], None, 50, 0)}
    with pytest.raises(HTTPException) as senior:
        svc.decide(row.id, "APPROVED", p["zbh"], None)
    assert senior.value.status_code == 403
    assert svc.decide(row.id, "APPROVED", p["arbh"], None).status == "APPROVED"


def test_manager_without_a_team_sees_an_empty_dashboard_not_every_mr(db_session: Session, chart) -> None:
    lonely = _user(db_session, "MANAGER", "lonely")
    assert DashboardService(db_session).get_manager_dashboard(lonely.id).team_size == 0
    assert DashboardService(db_session).get_manager_dashboard(chart["zbh"].id).team_size == 4
