"""Task Assignment System, tested through the real HTTP API.

Covers who may assign to whom, who sees what, the assignee/reviewer workflow, Admin controls, overdue logic,
notifications and reminders. Every check goes through FastAPI (RBAC + service), not UI hiding.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.notifications.models import Notification
from app.modules.tasks.models import Task, TaskHistory
from app.modules.tasks.reminders import run_task_reminders
from app.modules.users.models import User
from tests.test_rbac_policy import _assign
from tests.test_security_phase1 import _create_user

API = "/api/v1/tasks"


@dataclass
class Team:
    admin: dict[str, str]
    mgr_a: dict[str, str]
    mgr_b: dict[str, str]
    mr_a: dict[str, str]
    mr_a2: dict[str, str]
    mr_b: dict[str, str]
    mgr_a_id: int
    mgr_b_id: int
    mr_a_id: int
    mr_a2_id: int
    mr_b_id: int


@pytest.fixture
def team(client: TestClient, admin_headers: dict[str, str]) -> Team:
    mgr_a_id, _, mgr_a = _create_user(client, admin_headers, "MANAGER")
    mgr_b_id, _, mgr_b = _create_user(client, admin_headers, "MANAGER")
    mr_a_id, _, mr_a = _create_user(client, admin_headers, "MR")
    mr_a2_id, _, mr_a2 = _create_user(client, admin_headers, "MR")
    mr_b_id, _, mr_b = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_a_id, mgr_a_id)
    _assign(client, admin_headers, mr_a2_id, mgr_a_id)
    _assign(client, admin_headers, mr_b_id, mgr_b_id)
    return Team(admin_headers, mgr_a, mgr_b, mr_a, mr_a2, mr_b, mgr_a_id, mgr_b_id, mr_a_id, mr_a2_id, mr_b_id)


def _due(days: int = 3) -> str:
    return (ist_today() + dt.timedelta(days=days)).isoformat()


def _create(client: TestClient, headers: dict[str, str], **body) -> dict:
    payload = {"title": body.pop("title", "Visit Dr. Rao"), "due_date": body.pop("due_date", _due()), **body}
    res = client.post(API, headers=headers, json=payload)
    assert res.status_code == 201, res.text
    return res.json()


def _one(client: TestClient, headers: dict[str, str], assignee: int, **body) -> dict:
    return _create(client, headers, assignee_ids=[assignee], **body)["tasks"][0]


def _act(client: TestClient, headers: dict[str, str], task_id: int, action: str, body: dict | None = None):
    return client.post(f"{API}/{task_id}/{action}", headers=headers, json=body or {})


def _ids(client: TestClient, headers: dict[str, str], **params) -> set[int]:
    res = client.get(API, headers=headers, params={"limit": 200, **params})
    assert res.status_code == 200, res.text
    return {t["id"] for t in res.json()}


# ---------------------------------------------------------------- assignment rules
def test_admin_assigns_to_one_several_and_whole_teams(client: TestClient, team: Team) -> None:
    single = _create(client, team.admin, assignee_ids=[team.mr_a_id], priority="URGENT",
                     instructions="Carry the brochure", start_date=ist_today().isoformat(), due_time="17:30:00")
    assert single["created_count"] == 1
    t = single["tasks"][0]
    assert (t["status"], t["priority"], t["instructions"], t["due_time"]) == ("ASSIGNED", "URGENT",
                                                                              "Carry the brochure", "17:30:00")
    assert [h["action"] for h in t["history"]] == ["CREATED"]

    several = _create(client, team.admin, assignee_ids=[team.mr_a_id, team.mr_b_id, team.mgr_b_id])
    assert several["created_count"] == 3
    assert {x["assigned_to_id"] for x in several["tasks"]} == {team.mr_a_id, team.mr_b_id, team.mgr_b_id}
    assert len({x["group_uuid"] for x in several["tasks"]}) == 1  # one assignment, one row per person

    whole = _create(client, team.admin, team_manager_ids=[team.mgr_a_id, team.mgr_b_id])
    assert {x["assigned_to_id"] for x in whole["tasks"]} == {team.mr_a_id, team.mr_a2_id, team.mr_b_id}


def test_admin_can_assign_to_a_manager(client: TestClient, team: Team) -> None:
    t = _one(client, team.admin, team.mgr_a_id)
    assert t["assigned_to_role"] == "MANAGER"
    assert t["id"] in _ids(client, team.mgr_a, view="mine")


def test_manager_assigns_only_to_own_active_mrs(client: TestClient, team: Team) -> None:
    created = _create(client, team.mgr_a, assignee_ids=[team.mr_a_id, team.mr_a2_id])
    assert created["created_count"] == 2
    own_team = _create(client, team.mgr_a, team_manager_ids=[team.mgr_a_id])
    assert own_team["created_count"] == 2
    for body in ({"assignee_ids": [team.mr_b_id]},  # another Manager's MR
                 {"assignee_ids": [team.mr_a_id, team.mr_b_id]},  # mixed: nothing is created
                 {"assignee_ids": [team.mgr_b_id]},  # another Manager
                 {"assignee_ids": [team.mgr_a_id]},  # themselves
                 {"team_manager_ids": [team.mgr_b_id]}):  # another Manager's whole team
        res = client.post(API, headers=team.mgr_a, json={"title": "Nope", "due_date": _due(), **body})
        assert res.status_code == 403, (body, res.text)


def test_mixed_rejection_creates_nothing(client: TestClient, team: Team, db_session: Session) -> None:
    before = db_session.query(Task).count()
    res = client.post(API, headers=team.mgr_a, json={"title": "Partial", "due_date": _due(),
                                                     "assignee_ids": [team.mr_a_id, team.mr_b_id]})
    assert res.status_code == 403
    assert db_session.query(Task).count() == before


def test_mr_cannot_assign(client: TestClient, team: Team) -> None:
    res = client.post(API, headers=team.mr_a, json={"title": "Self", "due_date": _due(), "assignee_ids": [team.mr_a_id]})
    assert res.status_code == 403
    assert client.get(f"{API}/assignable-employees", headers=team.mr_a).json() == []


def test_inactive_or_unknown_assignee_is_rejected(client: TestClient, team: Team, db_session: Session) -> None:
    user = db_session.get(User, team.mr_b_id)
    user.is_active = False
    db_session.commit()
    res = client.post(API, headers=team.admin, json={"title": "X", "due_date": _due(), "assignee_ids": [team.mr_b_id]})
    assert res.status_code == 422
    res = client.post(API, headers=team.admin, json={"title": "X", "due_date": _due(), "assignee_ids": [99999999]})
    assert res.status_code == 422
    assert team.mr_b_id not in {e["id"] for e in client.get(f"{API}/assignable-employees", headers=team.admin).json()}


def test_validation_rules(client: TestClient, team: Team) -> None:
    def post(**b):
        return client.post(API, headers=team.admin, json={"title": "Valid", "due_date": _due(), **b}).status_code
    assert post() == 422  # no assignee
    assert post(assignee_ids=[team.mr_a_id], priority="CRITICAL") == 422
    assert post(assignee_ids=[team.mr_a_id], due_date=_due(-1)) == 422  # due in the past
    assert post(assignee_ids=[team.mr_a_id], start_date=_due(5), due_date=_due(2)) == 422


def test_assignable_employees_per_role(client: TestClient, team: Team) -> None:
    mgr = {e["id"] for e in client.get(f"{API}/assignable-employees", headers=team.mgr_a).json()}
    assert mgr == {team.mr_a_id, team.mr_a2_id}
    admin = client.get(f"{API}/assignable-employees", headers=team.admin, params={"manager_id": team.mgr_a_id}).json()
    assert {e["id"] for e in admin} == {team.mr_a_id, team.mr_a2_id}
    assert all(e["manager_id"] == team.mgr_a_id for e in admin)
    managers = client.get(f"{API}/assignable-employees", headers=team.admin, params={"role": "MANAGER"}).json()
    assert {team.mgr_a_id, team.mgr_b_id} <= {e["id"] for e in managers}
    assert all(e["role"] == "MANAGER" for e in managers)


def test_client_uuid_makes_creation_idempotent(client: TestClient, team: Team) -> None:
    key = uuid.uuid4().hex
    a = _create(client, team.admin, assignee_ids=[team.mr_a_id, team.mr_b_id], client_uuid=key)
    b = _create(client, team.admin, assignee_ids=[team.mr_a_id, team.mr_b_id], client_uuid=key)
    assert a["group_uuid"] == b["group_uuid"]
    assert {t["id"] for t in a["tasks"]} == {t["id"] for t in b["tasks"]}


# ---------------------------------------------------------------- visibility and tampering
def test_visibility_by_role(client: TestClient, team: Team) -> None:
    t_a = _one(client, team.admin, team.mr_a_id)["id"]
    t_b = _one(client, team.admin, team.mr_b_id)["id"]
    t_mgr_a = _one(client, team.mgr_a, team.mr_a2_id)["id"]
    assert _ids(client, team.mr_a) >= {t_a} and not _ids(client, team.mr_a) & {t_b, t_mgr_a}
    assert {t_a, t_mgr_a} <= _ids(client, team.mgr_a) and t_b not in _ids(client, team.mgr_a)
    assert t_b in _ids(client, team.mgr_b) and not _ids(client, team.mgr_b) & {t_a, t_mgr_a}
    assert {t_a, t_b, t_mgr_a} <= _ids(client, team.admin)
    # the "assigned" view of a Manager is what they oversee, not their own tasks
    assert t_mgr_a in _ids(client, team.mgr_a, view="assigned")
    assert _ids(client, team.mr_a, view="assigned") == set()


def test_id_tampering_is_blocked(client: TestClient, team: Team) -> None:
    t_b = _one(client, team.admin, team.mr_b_id)["id"]
    for who in (team.mr_a, team.mgr_a):
        assert client.get(f"{API}/{t_b}", headers=who).status_code == 404
        for action, body in (("start", {}), ("progress", {"note": "x"}), ("submit", {"completion_note": "done"}),
                             ("comments", {"message": "hi"}), ("complete", {}),
                             ("review", {"decision": "APPROVED"})):
            assert _act(client, who, t_b, action, body).status_code in (403, 404), action
    assert client.get(API, headers=team.mgr_a, params={"manager_id": team.mgr_b_id}).status_code == 403
    assert client.get(API, headers=team.mr_a, params={"assignee_id": team.mr_b_id}).json() == []


def test_manager_cannot_work_on_their_mrs_task_or_use_admin_powers(client: TestClient, team: Team) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    assert _act(client, team.mgr_a, t, "start").status_code == 403  # only the assignee works on it
    assert client.put(f"{API}/{t}", headers=team.mgr_a, json={"title": "Changed"}).status_code == 403
    assert _act(client, team.mgr_a, t, "cancel", {"reason": "not needed"}).status_code == 403
    assert client.delete(f"{API}/{t}", headers=team.admin).status_code == 405  # no hard delete for anyone


def test_reassigned_mr_tasks_follow_the_team(client: TestClient, team: Team) -> None:
    by_admin = _one(client, team.admin, team.mr_a_id)["id"]
    by_mgr_a = _one(client, team.mgr_a, team.mr_a_id)["id"]
    _assign(client, team.admin, team.mr_a_id, team.mgr_b_id)  # MR A moves to Manager B
    seen_a = _ids(client, team.mgr_a)
    assert by_admin not in seen_a  # no longer their team
    assert by_mgr_a in seen_a  # they created it: history stays visible to them
    assert {by_admin, by_mgr_a} <= _ids(client, team.mgr_b)
    t = client.get(f"{API}/{by_mgr_a}", headers=team.admin).json()
    assert (t["created_by_id"], t["assigned_to_id"]) == (team.mgr_a_id, team.mr_a_id)  # original facts kept
    assert client.post(API, headers=team.mgr_a, json={"title": "Old team", "due_date": _due(),
                                                      "assignee_ids": [team.mr_a_id]}).status_code == 403


# ---------------------------------------------------------------- workflow
def test_full_workflow_with_rejection_and_resubmission(client: TestClient, team: Team, db_session: Session) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    assert _act(client, team.mr_a, t, "submit", {"completion_note": "done"}).status_code == 409  # not started
    assert _act(client, team.mr_a, t, "progress", {"note": "x"}).status_code == 409
    r = _act(client, team.mr_a, t, "start")
    assert r.json()["status"] == "IN_PROGRESS" and r.json()["started_at"]
    assert _act(client, team.mr_a, t, "start").status_code == 409
    r = _act(client, team.mr_a, t, "progress", {"note": "Met the doctor", "progress_percent": 60})
    assert r.json()["progress_percent"] == 60
    r = _act(client, team.mr_a, t, "submit", {"completion_note": "Feedback collected"})
    assert r.json()["status"] == "SUBMITTED" and r.json()["submitted_at"]
    assert "approve" not in r.json()["allowed_actions"]  # the assignee never completes their own task

    assert _act(client, team.mr_a, t, "review", {"decision": "APPROVED"}).status_code == 403
    assert _act(client, team.mgr_a, t, "review", {"decision": "REJECTED"}).status_code == 422  # reason required
    r = _act(client, team.mgr_a, t, "review", {"decision": "REJECTED", "reason": "Attach the doctor's remarks"})
    assert r.json()["status"] == "REOPENED" and r.json()["completed_at"] is None

    _act(client, team.mr_a, t, "start")
    _act(client, team.mr_a, t, "submit", {"completion_note": "Remarks added"})
    r = _act(client, team.mgr_a, t, "review", {"decision": "APPROVED"})
    body = r.json()
    assert (body["status"], body["progress_percent"]) == ("COMPLETED", 100)
    assert body["completed_at"] and body["reviewed_by_id"] == team.mgr_a_id
    assert [h["action"] for h in body["history"]] == [
        "CREATED", "STARTED", "PROGRESS", "SUBMITTED", "REJECTED", "STARTED", "SUBMITTED", "APPROVED"]
    assert body["history"][4]["note"] == "Attach the doctor's remarks"
    assert db_session.query(Task).get(t).submission_count == 2
    assert _act(client, team.mgr_a, t, "review", {"decision": "APPROVED"}).status_code == 409


def test_admin_reviews_any_task_and_self_assigned_needs_admin(client: TestClient, team: Team) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    _act(client, team.mr_a, t, "start")
    _act(client, team.mr_a, t, "submit", {"completion_note": "ok"})
    assert _act(client, team.mgr_b, t, "review", {"decision": "APPROVED"}).status_code == 404  # not their team
    assert _act(client, team.admin, t, "review", {"decision": "APPROVED"}).json()["status"] == "COMPLETED"


def test_legacy_complete_submits_instead_of_completing(client: TestClient, team: Team) -> None:
    t = _one(client, team.admin, team.mr_a_id)["id"]
    r = _act(client, team.mr_a, t, "complete")
    assert r.status_code == 200 and r.json()["status"] == "SUBMITTED"
    r = _act(client, team.mr_a, t, "complete")  # a second tap never toggles it back
    assert r.json()["status"] == "SUBMITTED"


def test_admin_edit_cancel_reopen_with_history(client: TestClient, team: Team, db_session: Session) -> None:
    t = _one(client, team.admin, team.mr_a_id)["id"]
    r = client.put(f"{API}/{t}", headers=team.admin, json={"priority": "HIGH", "due_date": _due(6)})
    assert r.status_code == 200 and r.json()["priority"] == "HIGH"
    assert r.json()["history"][-1]["action"] == "EDITED"
    assert _act(client, team.admin, t, "cancel", {"reason": ""}).status_code == 422
    r = _act(client, team.admin, t, "cancel", {"reason": "Doctor on leave"})
    assert (r.json()["status"], r.json()["cancel_reason"]) == ("CANCELLED", "Doctor on leave")
    assert _act(client, team.mr_a, t, "start").status_code == 409
    assert client.put(f"{API}/{t}", headers=team.admin, json={"title": "Late"}).status_code == 409
    r = _act(client, team.admin, t, "reopen", {"reason": "Doctor is back"})
    assert r.json()["status"] == "REOPENED" and r.json()["cancelled_at"] is None
    actions = [h.action for h in db_session.query(TaskHistory).filter(TaskHistory.task_id == t).order_by(TaskHistory.id)]
    assert actions == ["CREATED", "EDITED", "CANCELLED", "REOPENED"]
    assert _act(client, team.mr_a, t, "start").status_code == 200


def test_allowed_actions_per_caller(client: TestClient, team: Team) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    acts = lambda h: set(client.get(f"{API}/{t}", headers=h).json()["allowed_actions"])  # noqa: E731
    assert acts(team.mr_a) == {"start", "comment"}
    assert acts(team.mgr_a) == {"comment"}
    assert {"edit", "cancel", "comment"} <= acts(team.admin)


# ---------------------------------------------------------------- overdue, summary, notifications, reminders
def test_overdue_is_computed_without_changing_status(client: TestClient, team: Team, db_session: Session) -> None:
    late = _one(client, team.admin, team.mr_a_id)["id"]
    timed = _one(client, team.admin, team.mr_a_id, due_date=ist_today().isoformat(), due_time="00:00:01")["id"]
    row = db_session.get(Task, late)
    row.due_date = ist_today() - dt.timedelta(days=2)
    db_session.commit()
    detail = client.get(f"{API}/{late}", headers=team.mr_a).json()
    assert detail["is_overdue"] is True and detail["status"] == "ASSIGNED"
    assert client.get(f"{API}/{timed}", headers=team.mr_a).json()["is_overdue"] is True
    assert {late, timed} <= _ids(client, team.mr_a, overdue_only=True)
    # submitted work is not overdue (the MR did their part)
    _act(client, team.mr_a, late, "start")
    _act(client, team.mr_a, late, "submit", {"completion_note": "done late"})
    assert client.get(f"{API}/{late}", headers=team.mr_a).json()["is_overdue"] is False


def test_summary_counts_and_awaiting_review(client: TestClient, team: Team) -> None:
    t1 = _one(client, team.mgr_a, team.mr_a_id)["id"]
    _one(client, team.mgr_a, team.mr_a_id)
    _act(client, team.mr_a, t1, "start")
    s = client.get(f"{API}/summary", headers=team.mr_a, params={"view": "mine"}).json()
    assert (s["pending_count"], s["in_progress_count"]) == (1, 1)
    _act(client, team.mr_a, t1, "submit", {"completion_note": "ok"})
    assert client.get(f"{API}/summary", headers=team.mgr_a).json()["awaiting_my_review_count"] == 1
    assert client.get(f"{API}/summary", headers=team.mgr_b).json()["awaiting_my_review_count"] == 0
    assert t1 in _ids(client, team.mgr_a, awaiting_my_review=True)


def _notes(db: Session, user_id: int, ref_prefix: str) -> list[Notification]:
    return db.query(Notification).filter(Notification.user_id == user_id,
                                         Notification.reference_id.like(f"{ref_prefix}%")).all()


def test_notifications_on_each_step(client: TestClient, team: Team, db_session: Session) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    assert len(_notes(db_session, team.mr_a_id, f"task:{t}:ASSIGNED")) == 1
    _act(client, team.mr_a, t, "start")
    _act(client, team.mr_a, t, "submit", {"completion_note": "ok"})
    assert len(_notes(db_session, team.mgr_a_id, f"task:{t}:SUBMITTED")) == 1
    _act(client, team.mgr_a, t, "review", {"decision": "REJECTED", "reason": "redo please"})
    assert len(_notes(db_session, team.mr_a_id, f"task:{t}:REJECTED")) == 1
    _act(client, team.mr_a, t, "start")
    _act(client, team.mr_a, t, "submit", {"completion_note": "redone"})
    assert len(_notes(db_session, team.mgr_a_id, f"task:{t}:SUBMITTED")) == 2  # each submission notifies
    _act(client, team.mgr_a, t, "review", {"decision": "APPROVED"})
    assert len(_notes(db_session, team.mr_a_id, f"task:{t}:APPROVED")) == 1
    assert all(n.notification_type == "TASK" for n in _notes(db_session, team.mr_a_id, f"task:{t}:"))


def test_reminders_due_soon_and_overdue_are_sent_once(client: TestClient, team: Team, db_session: Session) -> None:
    soon = _one(client, team.mgr_a, team.mr_a_id, due_date=_due(1))["id"]
    late = _one(client, team.mgr_a, team.mr_a_id)["id"]
    done = _one(client, team.mgr_a, team.mr_a_id)["id"]
    _act(client, team.mr_a, done, "start")
    _act(client, team.mr_a, done, "submit", {"completion_note": "ok"})
    for tid in (late, done):
        db_session.get(Task, tid).due_date = ist_today() - dt.timedelta(days=1)
    db_session.commit()
    noon_ist_utc = dt.datetime.combine(ist_today(), dt.time(6, 30))  # 12:00 IST
    run_task_reminders(db_session, now=noon_ist_utc)
    run_task_reminders(db_session, now=noon_ist_utc)  # a second run sends nothing new
    assert len(_notes(db_session, team.mr_a_id, f"task:{soon}:DUE")) == 1
    assert len(_notes(db_session, team.mr_a_id, f"task:{late}:OVERDUE:")) == 1
    assert len(_notes(db_session, team.mgr_a_id, f"task:{late}:OVERDUE_CREATOR")) == 1
    assert _notes(db_session, team.mr_a_id, f"task:{done}:OVERDUE") == []  # submitted: no reminder
    early = dt.datetime.combine(ist_today(), dt.time(1, 0))  # 06:30 IST: too early
    assert run_task_reminders(db_session, now=early) == {"due_soon": 0, "overdue": 0}


def test_comments_by_viewers_only(client: TestClient, team: Team) -> None:
    t = _one(client, team.mgr_a, team.mr_a_id)["id"]
    assert _act(client, team.mr_a, t, "comments", {"message": "On it"}).status_code == 201
    assert _act(client, team.mgr_a, t, "comments", {"message": "Thanks"}).status_code == 201
    assert _act(client, team.mr_b, t, "comments", {"message": "Peek"}).status_code == 404
    assert client.get(f"{API}/{t}", headers=team.admin).json()["comments_count"] == 2
