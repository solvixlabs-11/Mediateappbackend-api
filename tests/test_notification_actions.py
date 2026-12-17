"""Approve / Reject from Notifications: the server tells each user which notification they may act on.

* A submitted Leave notifies the requester's Manager (the Admins when there is none); a Tour Plan already did.
* ``action.can_act`` is true only while the request is PENDING and the caller may decide it (same rules as the real
  decision endpoints); the requester, other teams' Managers and MRs never get it.
* After someone decides, the approver's notification shows the live status and ``can_act`` is false, and the
  requester gets a "Leave approved / rejected" notification that carries the final status.
"""

# ruff: noqa: F811
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.timezone import ist_today
from app.modules.notifications.models import Notification
from tests.conftest import TestingSessionLocal
from tests.test_customer_isolation import Team, team  # noqa: F401
from tests.test_security_phase1 import _decide, _submit_leave
from tests.test_tour_plan_v2 import API, _areas, _day, _entry, _give, _save, _submit

NOTES = "/api/v1/notifications"


def _submitted_mr_plan(client: TestClient, t: Team):
    """MR A submits a plan for a month far ahead, so these approvals never touch the months other tests report on."""
    year, month = ist_today().year + 3, 3
    areas = _areas(3)[:2]
    _give(client, t.admin, t.id_a, *areas)
    res = _save(client, t.mr_a, year, month, [_entry(_day(year, month, 1), areas[0]), _entry(_day(year, month, 2), areas[1])])
    assert res.status_code == 200, res.text
    sub = _submit(client, t.mr_a, year, month)
    assert sub.status_code == 200, sub.text
    return year, month, sub.json()["id"], areas


def _mine(client: TestClient, headers: dict, ref_prefix: str) -> list[dict]:
    res = client.get(NOTES, headers=headers, params={"limit": 200})
    assert res.status_code == 200, res.text
    return [n for n in res.json() if (n["reference_id"] or "").startswith(ref_prefix)]


def _only(client: TestClient, headers: dict, ref_prefix: str) -> dict:
    found = _mine(client, headers, ref_prefix)
    assert len(found) == 1, found
    return found[0]


# ------------------------------------------------------------------ leave
def test_leave_submit_notifies_only_the_managers_who_can_decide(client: TestClient, team: Team) -> None:
    leave_id, approval_id = _submit_leave(client, team.mr_a)
    ref = f"leave:{approval_id}:SUBMITTED"

    n = _only(client, team.mgr_a, ref)
    assert n["notification_type"] == "LEAVE"
    action = n["action"]
    assert action["kind"] == "LEAVE" and action["role"] == "APPROVER"
    assert action["entity_id"] == approval_id and action["status"] == "PENDING" and action["can_act"] is True
    assert action["requester_name"]
    labels = {f["label"]: f["value"] for f in action["fields"]}
    assert labels["Leave type"] == "Casual" and labels["Days"] == "1" and labels["Reason"] == "Security test leave"

    # nobody else is told: not the requester, not another team's Manager, not a teammate
    for other in (team.mr_a, team.mgr_b, team.mr_b):
        assert _mine(client, other, ref) == []
    assert leave_id


def test_approve_from_the_notification_flow_updates_status_and_notifies_the_requester(
    client: TestClient, team: Team
) -> None:
    _, approval_id = _submit_leave(client, team.mr_a)
    n = _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")
    assert n["action"]["can_act"] is True

    # the app calls the real approvals endpoint with the id the notification carried
    res = _decide(client, team.mgr_a, n["action"]["entity_id"], "APPROVED", "ok")
    assert res.status_code == 200, res.text

    after = _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")
    assert after["action"]["status"] == "APPROVED" and after["action"]["can_act"] is False

    told = _only(client, team.mr_a, f"leave:{approval_id}:APPROVED")
    assert told["title"] == "Leave approved"
    assert told["action"]["role"] == "REQUESTER" and told["action"]["status"] == "APPROVED"
    assert told["action"]["can_act"] is False


def test_reject_needs_a_reason_then_shows_rejected_with_the_reason(client: TestClient, team: Team) -> None:
    _, approval_id = _submit_leave(client, team.mr_a)
    assert _decide(client, team.mgr_a, approval_id, "REJECTED", None).status_code == 422  # still pending
    assert _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")["action"]["can_act"] is True

    assert _decide(client, team.mgr_a, approval_id, "REJECTED", "Month-end closing").status_code == 200
    assert _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")["action"]["status"] == "REJECTED"
    told = _only(client, team.mr_a, f"leave:{approval_id}:REJECTED")
    assert told["action"]["status"] == "REJECTED"
    assert "Month-end closing" in told["body"]
    assert {f["label"]: f["value"] for f in told["action"]["fields"]}["Rejection reason"] == "Month-end closing"


def test_a_second_decision_is_refused_and_the_status_is_not_flipped(client: TestClient, team: Team) -> None:
    _, approval_id = _submit_leave(client, team.mr_a)
    assert _decide(client, team.mgr_a, approval_id, "APPROVED").status_code == 200
    again = _decide(client, team.mgr_a, approval_id, "REJECTED", "changed my mind")
    assert again.status_code == 409  # the app shows this message and refreshes the list
    assert _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")["action"]["status"] == "APPROVED"


def test_admin_receives_the_leave_of_a_manager_and_may_decide_it(client: TestClient, team: Team) -> None:
    _, approval_id = _submit_leave(client, team.mgr_a)
    ref = f"leave:{approval_id}:SUBMITTED"
    assert _mine(client, team.mgr_a, ref) == []  # a Manager never decides their own request
    n = _only(client, team.admin, ref)
    assert n["action"]["can_act"] is True
    assert _decide(client, team.admin, approval_id, "APPROVED").status_code == 200
    assert _only(client, team.admin, ref)["action"]["can_act"] is False


def test_cancelling_the_leave_closes_the_approvers_notification(client: TestClient, team: Team) -> None:
    leave_id, approval_id = _submit_leave(client, team.mr_a)
    # an MR cannot cancel a submitted leave (project rule); an Admin can
    assert client.post(f"/api/v1/leaves/{leave_id}/cancel", headers=team.mr_a).status_code == 403
    assert client.post(f"/api/v1/leaves/{leave_id}/cancel", headers=team.admin).status_code == 200
    action = _only(client, team.mgr_a, f"leave:{approval_id}:SUBMITTED")["action"]
    assert action["status"] == "CANCELLED" and action["can_act"] is False


def test_a_notification_that_points_at_someone_elses_request_gives_no_action(client: TestClient, team: Team) -> None:
    """A forged reference cannot grant Approve: the action comes from the real request and the caller's rights."""
    _, approval_id = _submit_leave(client, team.mr_a)
    with TestingSessionLocal() as db:
        db.add(Notification(user_id=team.id_mgr_b, title="Leave request", body="forged", notification_type="LEAVE",
                            reference_id=f"leave:{approval_id}:SUBMITTED"))
        db.commit()
    n = _only(client, team.mgr_b, f"leave:{approval_id}:SUBMITTED")
    assert n["action"]["can_act"] is False  # not that MR's Manager
    assert _decide(client, team.mgr_b, approval_id, "APPROVED").status_code == 404


def test_unrelated_notifications_have_no_action(client: TestClient, team: Team) -> None:
    with TestingSessionLocal() as db:
        db.add(Notification(user_id=team.id_mgr_a, title="Hello", body="General notice", notification_type="ANNOUNCEMENT",
                            reference_id="broadcast-0"))
        db.commit()
    assert _only(client, team.mgr_a, "broadcast-0")["action"] is None


# ------------------------------------------------------------------ tour plan
def test_submitted_tour_plan_is_actionable_by_the_mrs_manager_only(client: TestClient, team: Team) -> None:
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    n = _only(client, team.mgr_a, f"tp:{plan_id}:SUBMITTED")
    action = n["action"]
    assert action["kind"] == "TOURPLAN" and action["role"] == "APPROVER" and action["entity_id"] == plan_id
    assert action["status"] == "PENDING" and action["can_act"] is True
    labels = {f["label"]: f["value"] for f in action["fields"]}
    assert labels["Working days"] == "2" and labels["Submission"] == "#1"
    assert _mine(client, team.mgr_b, f"tp:{plan_id}:SUBMITTED") == []


def test_approve_and_reject_a_tour_plan_from_the_notification(client: TestClient, team: Team) -> None:
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    ref = f"tp:{plan_id}:SUBMITTED"
    assert client.post(f"{API}/{plan_id}/reject", headers=team.mgr_a, json={"remarks": ""}).status_code == 422
    assert _only(client, team.mgr_a, ref)["action"]["can_act"] is True  # a refused call changes nothing

    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a, json={}).status_code == 200
    action = _only(client, team.mgr_a, ref)["action"]
    assert action["status"] == "APPROVED" and action["can_act"] is False

    told = _only(client, team.mr_a, f"tp:{plan_id}:APPROVED")
    assert told["action"]["role"] == "REQUESTER" and told["action"]["status"] == "APPROVED"
    assert told["action"]["can_act"] is False


def test_rejected_tour_plan_shows_rejected_to_both(client: TestClient, team: Team) -> None:
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/reject", headers=team.mgr_a, json={"remarks": "Wrong areas"}).status_code == 200
    assert _only(client, team.mgr_a, f"tp:{plan_id}:SUBMITTED")["action"]["status"] == "REJECTED"
    told = _only(client, team.mr_a, f"tp:{plan_id}:REJECTED")
    assert told["action"]["status"] == "REJECTED" and "Wrong areas" in told["body"]


def test_decided_elsewhere_the_manager_sees_it_resolved(client: TestClient, team: Team) -> None:
    """Admin decides first: the Manager's notification turns into a status, with no buttons."""
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/approve", headers=team.admin, json={}).status_code == 200
    action = _only(client, team.mgr_a, f"tp:{plan_id}:SUBMITTED")["action"]
    assert action["status"] == "APPROVED" and action["can_act"] is False
    assert client.post(f"{API}/{plan_id}/approve", headers=team.mgr_a, json={}).status_code == 409


def test_a_resubmitted_plan_closes_the_old_notification(client: TestClient, team: Team) -> None:
    year, month, plan_id, _ = _submitted_mr_plan(client, team)
    assert client.post(f"{API}/{plan_id}/return", headers=team.mgr_a, json={"remarks": "Fix day 2"}).status_code == 200
    assert client.post(f"{API}/me/{year}/{month}/submit", headers=team.mr_a).status_code == 200

    old = _only(client, team.mgr_a, f"tp:{plan_id}:SUBMITTED:1")["action"]
    new = _only(client, team.mgr_a, f"tp:{plan_id}:SUBMITTED:2")["action"]
    assert old["can_act"] is False and old["status"] != "PENDING"
    assert new["can_act"] is True and new["status"] == "PENDING"


# ------------------------------------------------------------------ area change of an approved day
def test_area_change_request_is_actionable_by_the_mrs_manager_and_resolves_after_the_decision(
    client: TestClient, team: Team
) -> None:
    from tests.test_tour_plan_v2 import _approved_plan_with_entry

    _, entry_id, _, a2, _ = _approved_plan_with_entry(client, team)
    _give(client, team.admin, team.id_a, a2)
    made = client.post(f"{API}/entries/{entry_id}/change-requests", headers=team.mr_a,
                       json={"to_area_id": a2, "reason": "Doctor shifted clinic"})
    assert made.status_code == 201, made.text
    change_id = made.json()["id"]

    n = _only(client, team.mgr_a, f"tpcr:{change_id}:CREATED")
    action = n["action"]
    assert action["kind"] == "CHANGE_REQUEST" and action["role"] == "APPROVER" and action["entity_id"] == change_id
    assert action["status"] == "PENDING" and action["can_act"] is True
    labels = {f["label"]: f["value"] for f in action["fields"]}
    assert labels["Reason"] == "Doctor shifted clinic" and labels["From"] != labels["To"]
    assert _mine(client, team.mgr_b, f"tpcr:{change_id}:CREATED") == []  # another team's Manager is not told

    done = client.post(f"{API}/change-requests/{change_id}/decide", headers=team.mgr_a,
                       json={"decision": "REJECTED", "remarks": "Keep the plan"})
    assert done.status_code == 200, done.text
    after = _only(client, team.mgr_a, f"tpcr:{change_id}:CREATED")["action"]
    assert after["status"] == "REJECTED" and after["can_act"] is False
    told = _only(client, team.mr_a, f"tpcr:{change_id}:REJECTED")["action"]
    assert told["role"] == "REQUESTER" and told["status"] == "REJECTED"


def test_admin_is_asked_too_when_the_mr_has_a_manager(client: TestClient, team: Team) -> None:
    _, approval_id = _submit_leave(client, team.mr_a)
    ref = f"leave:{approval_id}:SUBMITTED"
    assert _only(client, team.mgr_a, ref)["action"]["can_act"] is True
    admin_note = _only(client, team.admin, ref)
    assert admin_note["action"]["role"] == "APPROVER" and admin_note["action"]["can_act"] is True


def test_tour_plan_submit_reaches_the_admin_as_well_as_the_manager(client: TestClient, team: Team) -> None:
    _, _, plan_id, _ = _submitted_mr_plan(client, team)
    prefix = f"tp:{plan_id}:SUBMITTED"
    assert _mine(client, team.mgr_a, prefix)
    note = _only(client, team.admin, prefix)
    assert note["action"]["kind"] == "TOURPLAN" and note["action"]["can_act"] is True


def test_notification_time_is_marked_utc(client: TestClient) -> None:
    """Stored times are naive UTC; they must go out marked UTC so phones show the right IST time."""
    from datetime import UTC, datetime

    from app.modules.notifications.schemas import NotificationResponse

    naive = datetime(2026, 12, 17, 4, 30)
    out = NotificationResponse(
        id=1, user_id=1, title="t", body="b", notification_type="X", is_read=False, created_at=naive
    ).model_dump(mode="json")
    assert datetime.fromisoformat(out["created_at"].replace("Z", "+00:00")) == naive.replace(tzinfo=UTC)


def test_new_area_request_is_actionable_by_admin_only_and_resolves_after_the_decision(
    client: TestClient, team: Team
) -> None:
    from tests.test_tour_plan_v2 import _area_request

    year, month = ist_today().year + 3, 5
    area = _areas(3)[2]
    made = _area_request(client, team.mr_a, year, month, 10, area_id=area)
    assert made.status_code == 201, made.text
    req_id = made.json()["id"]
    ref = f"tpar:{req_id}:CREATED"

    note = _only(client, team.admin, ref)["action"]
    assert note["kind"] == "AREA_REQUEST" and note["role"] == "APPROVER" and note["entity_id"] == req_id
    assert note["status"] == "PENDING" and note["can_act"] is True
    assert {f["label"] for f in note["fields"]} >= {"Date", "Area", "Reason"}
    assert _only(client, team.mgr_a, ref)["action"]["can_act"] is False  # the Manager is told, only Admin decides

    done = client.post(f"{API}/area-requests/{req_id}/decide", headers=team.admin,
                       json={"decision": "REJECTED", "remarks": "Not needed"})
    assert done.status_code == 200, done.text
    after = _only(client, team.admin, ref)["action"]
    assert after["status"] == "REJECTED" and after["can_act"] is False
