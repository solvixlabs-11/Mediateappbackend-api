"""Working With (joint call): an MR can only name their own assigned Manager, which /hierarchy/me returns."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_dcr_call_purpose import _visit
from tests.test_rbac_policy import _assign, _create_user


def test_mr_sees_own_manager_and_can_record_a_joint_call(client: TestClient, admin_headers: dict[str, str]) -> None:
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)

    me = client.get("/api/v1/hierarchy/me", headers=mr)
    assert me.status_code == 200, me.text
    assert me.json()["manager"]["id"] == mgr_id

    res = _visit(client, mr, visit_type="JOINT_WITH_MANAGER", call_purpose="GROUP", joint_manager_id=mgr_id)
    assert res.status_code in (200, 201), res.text
    body = res.json()
    assert body["joint_manager_id"] == mgr_id
    assert body["visit_type"] == "JOINT_WITH_MANAGER"


def test_mr_cannot_name_an_unrelated_manager(client: TestClient, admin_headers: dict[str, str]) -> None:
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    other_mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)

    res = _visit(client, mr, visit_type="JOINT_WITH_MANAGER", call_purpose="GROUP", joint_manager_id=other_mgr_id)
    assert res.status_code == 422
    assert "assigned manager" in res.text


def test_mr_without_a_manager_can_only_submit_independent_visits(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    _, _, mr = _create_user(client, admin_headers, "MR")

    assert client.get("/api/v1/hierarchy/me", headers=mr).json()["manager"] is None
    assert _visit(client, mr, visit_type="JOINT_WITH_MANAGER", call_purpose="GROUP", joint_manager_id=mgr_id).status_code == 422
    independent = _visit(client, mr, visit_type="INDEPENDENT")
    assert independent.status_code in (200, 201), independent.text
    assert independent.json()["joint_manager_id"] is None


def test_working_with_is_only_accepted_on_group_calls(client: TestClient, admin_headers: dict[str, str]) -> None:
    mgr_id, _, _ = _create_user(client, admin_headers, "MANAGER")
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)
    joint = {"visit_type": "JOINT_WITH_MANAGER", "joint_manager_id": mgr_id}
    for purpose in ("REGULAR", "REMINDER", None):  # a Regular / Reminder call is made alone
        res = _visit(client, mr, **joint, **({"call_purpose": purpose} if purpose else {}))
        assert res.status_code == 422 and res.headers.get("X-Error-Code") == "WORKING_WITH_GROUP_ONLY", purpose
    # a manager id without the joint type is not accepted either
    assert _visit(client, mr, call_purpose="GROUP", joint_manager_id=mgr_id).status_code == 422
    # Regular and Reminder calls without Working With are fine and store no manager
    for purpose in ("REGULAR", "REMINDER"):
        ok = _visit(client, mr, call_purpose=purpose, visit_type="INDEPENDENT")
        assert ok.status_code in (200, 201) and ok.json()["joint_manager_id"] is None
    # a Group Call may be made alone or with the assigned Manager
    assert _visit(client, mr, call_purpose="GROUP", visit_type="INDEPENDENT").status_code in (200, 201)
    group = _visit(client, mr, call_purpose="GROUP", **joint)
    assert group.status_code in (200, 201) and group.json()["joint_manager_id"] == mgr_id

