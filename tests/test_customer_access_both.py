"""Combined customer visibility (``CUSTOMER_ACCESS_MODE=both``, the default).

* A customer an MR created is visible to that MR.
* A customer assigned to an MR on the web is visible to that MR whoever created it.
* Admin sees everything; an MR never sees an unassigned customer someone else created.
* The same rule drives lists, details, visits and helper queries (``owned_pairs``).
"""

# ruff: noqa: F811
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.modules.customers import scope as scope_module
from app.modules.customers.models import Doctor
from app.modules.customers.scope import in_scope, owned_pairs, scope_for_user_ids
from tests.conftest import TestingSessionLocal
from tests.test_customer_assignments import _assign_customer
from tests.test_customer_isolation import Team, _listed, _make, _open, _visit, team  # noqa: F401

TYPES = ["DOCTOR", "CHEMIST", "STOCKIST"]


@pytest.mark.parametrize("ctype", TYPES)
def test_created_by_the_mr_is_visible_to_that_mr(client: TestClient, team: Team, ctype: str) -> None:
    own = _make(client, team.mr_a, ctype)
    assert own in _listed(client, team.mr_a, ctype)
    assert _open(client, team.mr_a, ctype, own).status_code == 200
    assert own not in _listed(client, team.mr_b, ctype)  # another MR, same Manager: still private
    assert _open(client, team.mr_b, ctype, own).status_code in (403, 404)
    assert _visit(client, team.mr_a, ctype, own).status_code == 201


@pytest.mark.parametrize("ctype", TYPES)
def test_assigned_on_the_web_is_visible_whoever_created_it(client: TestClient, team: Team, ctype: str) -> None:
    by_admin = _make(client, team.admin, ctype)
    by_mr_b = _make(client, team.mr_b, ctype)
    assert by_admin not in _listed(client, team.mr_a, ctype)  # not assigned yet: Admin-only
    assert _open(client, team.mr_a, ctype, by_admin).status_code in (403, 404)

    for cid in (by_admin, by_mr_b):
        assert _assign_customer(client, team.admin, ctype, cid, team.id_a).status_code == 201
        assert cid in _listed(client, team.mr_a, ctype)
        assert _open(client, team.mr_a, ctype, cid).status_code == 200
        assert _visit(client, team.mr_a, ctype, cid).status_code == 201
    assert by_admin not in _listed(client, team.mr_b, ctype)  # only the assignee gets it
    assert by_mr_b in _listed(client, team.mr_b, ctype)  # and a creator keeps seeing their own


@pytest.mark.parametrize("ctype", TYPES)
def test_both_rules_work_together_for_one_mr(client: TestClient, team: Team, ctype: str) -> None:
    own = _make(client, team.mr_a, ctype)
    assigned = _make(client, team.admin, ctype)
    other = _make(client, team.admin, ctype)
    _assign_customer(client, team.admin, ctype, assigned, team.id_a)
    seen = _listed(client, team.mr_a, ctype)
    assert {own, assigned} <= seen and other not in seen


@pytest.mark.parametrize("ctype", TYPES)
def test_admin_sees_every_customer(client: TestClient, team: Team, ctype: str) -> None:
    ids = [_make(client, team.admin, ctype), _make(client, team.mr_a, ctype), _make(client, team.mr_c, ctype)]
    assert set(ids) <= _listed(client, team.admin, ctype)


def test_reassigning_moves_access_but_a_creator_keeps_theirs(client: TestClient, team: Team) -> None:
    admin_made = _make(client, team.admin, "DOCTOR")
    own = _make(client, team.mr_a, "DOCTOR")
    assert _assign_customer(client, team.admin, "DOCTOR", admin_made, team.id_a).status_code == 201
    assert admin_made in _listed(client, team.mr_a, "DOCTOR")
    assert _assign_customer(client, team.admin, "DOCTOR", admin_made, team.id_b).status_code == 201  # closes MR A's
    seen = _listed(client, team.mr_a, "DOCTOR")
    assert admin_made not in seen and own in seen
    assert admin_made in _listed(client, team.mr_b, "DOCTOR")


def test_manager_sees_own_and_team_customers_created_or_assigned(client: TestClient, team: Team) -> None:
    team_assigned = _make(client, team.admin, "DOCTOR")
    team_created = _make(client, team.mr_b, "DOCTOR")
    foreign_assigned = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", team_assigned, team.id_a)
    _assign_customer(client, team.admin, "DOCTOR", foreign_assigned, team.id_c)  # another Manager's MR
    seen = _listed(client, team.mgr_a, "DOCTOR")
    assert {team_assigned, team_created} <= seen and foreign_assigned not in seen
    assert foreign_assigned in _listed(client, team.mgr_b, "DOCTOR")


def test_single_customer_check_and_owned_pairs_follow_the_same_rule(client: TestClient, team: Team) -> None:
    own = _make(client, team.mr_a, "DOCTOR")
    assigned = _make(client, team.admin, "DOCTOR")
    other = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", assigned, team.id_a)
    with TestingSessionLocal() as db:
        scope = scope_for_user_ids(db, [team.id_a])
        assert in_scope(db.get(Doctor, own), scope)
        assert in_scope(db.get(Doctor, assigned), scope)
        assert not in_scope(db.get(Doctor, other), scope)
        pairs = owned_pairs(db, Doctor, [team.id_a])
        assert {(own, team.id_a), (assigned, team.id_a)} <= set(pairs) and other not in {p[0] for p in pairs}
        assert len(pairs) == len(set(pairs))  # nothing is counted twice


def test_creator_only_and_assignment_only_modes_still_exist(client: TestClient, team: Team, monkeypatch) -> None:
    own = _make(client, team.mr_a, "DOCTOR")
    assigned = _make(client, team.admin, "DOCTOR")
    _assign_customer(client, team.admin, "DOCTOR", assigned, team.id_a)
    monkeypatch.setattr(scope_module, "access_mode", lambda: "creator")
    assert _listed(client, team.mr_a, "DOCTOR") >= {own} and assigned not in _listed(client, team.mr_a, "DOCTOR")
    monkeypatch.setattr(scope_module, "access_mode", lambda: "assignment")
    seen = _listed(client, team.mr_a, "DOCTOR")
    assert assigned in seen
    # created by the MR but with its own ON_CREATE assignment, so it is still visible in assignment mode
    assert own in seen
