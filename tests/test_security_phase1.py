"""Phase 1 security regression tests: registration hardening and approval authorization."""

from __future__ import annotations

import datetime as dt
import itertools
import uuid

import pytest
from fastapi.testclient import TestClient

PASSWORD = "Password@123"
_day_offsets = itertools.count(500, 20)


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    res = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture
def mr_headers(client: TestClient) -> dict[str, str]:
    return _login(client, "mr@mediatehealthcare.com", "Mr@123")


@pytest.fixture
def mgr_headers(client: TestClient) -> dict[str, str]:
    return _login(client, "manager@mediatehealthcare.com", "Manager@123")


def _create_user(
    client: TestClient, admin_headers: dict[str, str], role_code: str
) -> tuple[int, str, dict[str, str]]:
    email = f"sec_{role_code.lower()}_{uuid.uuid4().hex[:8]}@mediatehealthcare.com"
    res = client.post(
        "/api/v1/auth/register",
        headers=admin_headers,
        json={
            "email": email,
            "password": PASSWORD,
            "full_name": f"Sec {role_code} User",
            "role_code": role_code,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["id"], email, _login(client, email, PASSWORD)


def _submit_tour(client: TestClient, headers: dict[str, str]) -> int:
    start = dt.date.today() + dt.timedelta(days=next(_day_offsets))
    res = client.post(
        "/api/v1/tours",
        headers=headers,
        json={
            "title": "Sec tour",
            "start_date": start.isoformat(),
            "end_date": (start + dt.timedelta(days=2)).isoformat(),
        },
    )
    assert res.status_code == 201, res.text
    return int(res.json()["approval_request_id"])


def _submit_leave(client: TestClient, headers: dict[str, str]) -> tuple[int, int]:
    start = dt.date.today() + dt.timedelta(days=next(_day_offsets))
    res = client.post(
        "/api/v1/leaves",
        headers=headers,
        json={
            "leave_type": "CASUAL",
            "start_date": start.isoformat(),
            "end_date": start.isoformat(),
            "days_count": 1.0,
            "reason": "Security test leave",
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return int(body["id"]), int(body["approval_request_id"])


def _submit_expense(client: TestClient, headers: dict[str, str]) -> int:
    res = client.post(
        "/api/v1/expenses",
        headers=headers,
        json={
            "expense_date": dt.date.today().isoformat(),
            "expense_type": "TRAVEL_FARE",
            "amount": 100.0,
            "description": "Sec expense",
            "client_uuid": uuid.uuid4().hex,
        },
    )
    assert res.status_code == 201, res.text
    return int(res.json()["approval_request_id"])


def _decide(
    client: TestClient,
    headers: dict[str, str] | None,
    app_id: int,
    decision: str = "APPROVED",
    comments: str | None = "ok",
):
    return client.post(
        f"/api/v1/approvals/{app_id}/decision",
        headers=headers or {},
        json={"decision": decision, "comments": comments},
    )


# --------------------------------------------------------------------------
# Registration
# --------------------------------------------------------------------------
class TestRegistration:
    @pytest.mark.parametrize("role_code", ["ADMIN", "MANAGER", "MR"])
    def test_anonymous_registration_is_rejected(self, client: TestClient, role_code: str) -> None:
        email = f"anon_{role_code.lower()}_{uuid.uuid4().hex[:6]}@mediatehealthcare.com"
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": PASSWORD,
                "full_name": "Anonymous Attacker",
                "role_code": role_code,
            },
        )
        assert res.status_code in (401, 403)
        # no account was created
        login = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert login.status_code == 401

    def test_anonymous_registration_without_role_is_rejected(self, client: TestClient) -> None:
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"norole_{uuid.uuid4().hex[:6]}@mediatehealthcare.com",
                "password": PASSWORD,
                "full_name": "No Role",
            },
        )
        assert res.status_code in (401, 403)

    def test_client_supplied_role_id_is_ignored(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        email = f"roleid_{uuid.uuid4().hex[:6]}@mediatehealthcare.com"
        res = client.post(
            "/api/v1/auth/register",
            headers=admin_headers,
            json={
                "email": email,
                "password": PASSWORD,
                "full_name": "Role Id Tamper",
                "role_code": "MR",
                "role_id": 1,
            },
        )
        assert res.status_code == 201, res.text
        assert res.json()["role"] == "MR"

    def test_mr_cannot_register_anyone(
        self, client: TestClient, mr_headers: dict[str, str]
    ) -> None:
        res = client.post(
            "/api/v1/auth/register",
            headers=mr_headers,
            json={
                "email": f"x_{uuid.uuid4().hex[:6]}@mediatehealthcare.com",
                "password": PASSWORD,
                "full_name": "Escalation",
                "role_code": "ADMIN",
            },
        )
        assert res.status_code == 403

    def test_manager_cannot_create_admin_or_any_user(
        self, client: TestClient, mgr_headers: dict[str, str]
    ) -> None:
        for role in ("ADMIN", "MR"):
            res = client.post(
                "/api/v1/auth/register",
                headers=mgr_headers,
                json={
                    "email": f"m_{role}_{uuid.uuid4().hex[:6]}@mediatehealthcare.com",
                    "password": PASSWORD,
                    "full_name": "Manager Escalation",
                    "role_code": role,
                },
            )
            assert res.status_code == 403

    def test_admin_can_create_each_role_and_new_user_can_log_in_and_refresh(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        for role in ("MR", "MANAGER", "ADMIN"):
            _, email, headers = _create_user(client, admin_headers, role)
            me = client.get("/api/v1/auth/me", headers=headers)
            assert me.status_code == 200
            assert me.json()["role"] == role
        login = client.post(
            "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
        ).json()
        refreshed = client.post(
            "/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]}
        )
        assert refreshed.status_code == 200

    def test_unknown_role_is_rejected(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        res = client.post(
            "/api/v1/auth/register",
            headers=admin_headers,
            json={
                "email": f"bad_{uuid.uuid4().hex[:6]}@mediatehealthcare.com",
                "password": PASSWORD,
                "full_name": "Bad Role",
                "role_code": "SUPERUSER",
            },
        )
        assert res.status_code == 400

    def test_duplicate_registration_returns_409(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        _, email, _ = _create_user(client, admin_headers, "MR")
        res = client.post(
            "/api/v1/auth/register",
            headers=admin_headers,
            json={"email": email.upper(), "password": PASSWORD, "full_name": "Dup User"},
        )
        assert res.status_code == 409

    def test_existing_session_endpoints_still_work(
        self, client: TestClient, mr_headers: dict[str, str]
    ) -> None:
        assert client.get("/api/v1/auth/me", headers=mr_headers).status_code == 200
        assert client.get("/api/v1/auth/config").status_code == 200


# --------------------------------------------------------------------------
# Approvals
# --------------------------------------------------------------------------
class TestApprovalAuthorization:
    def test_anonymous_decision_is_rejected(self, client: TestClient) -> None:
        assert _decide(client, None, 1).status_code in (401, 403)

    def test_mr_cannot_decide_own_request(
        self, client: TestClient, mr_headers: dict[str, str]
    ) -> None:
        app_id = _submit_tour(client, mr_headers)
        assert _decide(client, mr_headers, app_id).status_code == 403
        # still pending and still approvable by the manager
        assert client.get("/api/v1/approvals/my-requests", headers=mr_headers).status_code == 200

    def test_mr_cannot_decide_another_employees_request(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        _, _, other_headers = _create_user(client, admin_headers, "MR")
        app_id = _submit_tour(client, other_headers)
        assert _decide(client, mr_headers, app_id).status_code == 403
        assert _decide(client, mr_headers, app_id, "REJECTED").status_code == 403

    def test_mr_cannot_read_another_employees_request(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        _, _, other_headers = _create_user(client, admin_headers, "MR")
        app_id = _submit_tour(client, other_headers)
        assert client.get(f"/api/v1/approvals/{app_id}", headers=mr_headers).status_code == 404
        assert client.get(f"/api/v1/approvals/{app_id}", headers=other_headers).status_code == 200

    def test_assigned_manager_can_approve(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
    ) -> None:
        app_id = _submit_tour(client, mr_headers)
        res = _decide(client, mgr_headers, app_id)
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "APPROVED"
        assert client.get(f"/api/v1/approvals/{app_id}", headers=mgr_headers).status_code == 200

    def test_unrelated_manager_cannot_decide_or_read(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        _, _, other_mgr = _create_user(client, admin_headers, "MANAGER")
        app_id = _submit_tour(client, mr_headers)
        assert _decide(client, other_mgr, app_id).status_code == 404
        assert client.get(f"/api/v1/approvals/{app_id}", headers=other_mgr).status_code == 404

    def test_manager_cannot_decide_own_request(
        self, client: TestClient, mgr_headers: dict[str, str]
    ) -> None:
        app_id = _submit_tour(client, mgr_headers)
        assert _decide(client, mgr_headers, app_id).status_code == 403

    def test_admin_can_approve_and_reject(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        ok = _decide(client, admin_headers, _submit_tour(client, mr_headers))
        assert ok.status_code == 200 and ok.json()["status"] == "APPROVED"
        rej = _decide(client, admin_headers, _submit_expense(client, mr_headers), "REJECTED", "no")
        assert rej.status_code == 200 and rej.json()["status"] == "REJECTED"

    def test_admin_cannot_decide_own_request(
        self, client: TestClient, admin_headers: dict[str, str]
    ) -> None:
        app_id = _submit_tour(client, admin_headers)
        assert _decide(client, admin_headers, app_id).status_code == 403

    def test_manager_request_decided_by_admin_only(
        self,
        client: TestClient,
        mgr_headers: dict[str, str],
        admin_headers: dict[str, str],
    ) -> None:
        app_id = _submit_leave(client, mgr_headers)[1]
        assert _decide(client, admin_headers, app_id).status_code == 200

    def test_duplicate_and_conflicting_decisions_return_409(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
    ) -> None:
        app_id = _submit_expense(client, mr_headers)
        assert _decide(client, mgr_headers, app_id).status_code == 200
        assert _decide(client, mgr_headers, app_id).status_code == 409
        assert _decide(client, mgr_headers, app_id, "REJECTED", "late").status_code == 409

    def test_invalid_and_unknown_request_ids(
        self, client: TestClient, mgr_headers: dict[str, str], admin_headers: dict[str, str]
    ) -> None:
        assert _decide(client, mgr_headers, 99999999).status_code == 404
        assert _decide(client, admin_headers, 99999999).status_code == 404
        res = client.post(
            "/api/v1/approvals/not-a-number/decision",
            headers=admin_headers,
            json={"decision": "APPROVED"},
        )
        assert res.status_code == 422

    def test_invalid_decision_value_and_missing_reject_comment(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
    ) -> None:
        app_id = _submit_expense(client, mr_headers)
        assert _decide(client, mgr_headers, app_id, "MAYBE").status_code == 400
        assert _decide(client, mgr_headers, app_id, "REJECTED", None).status_code == 422
        # still pending afterwards
        assert _decide(client, mgr_headers, app_id).status_code == 200

    def test_cancelled_leave_cannot_be_approved(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
    ) -> None:
        leave_id, app_id = _submit_leave(client, mr_headers)
        bal_before = client.get("/api/v1/leaves/balances", headers=mr_headers).json()
        cancel = client.post(f"/api/v1/leaves/{leave_id}/cancel", headers=mr_headers)
        assert cancel.status_code == 200
        assert _decide(client, mgr_headers, app_id).status_code == 409
        bal_after = client.get("/api/v1/leaves/balances", headers=mr_headers).json()
        assert bal_after["casual_leave_balance"] == bal_before["casual_leave_balance"]
        leaves = client.get("/api/v1/leaves", headers=mr_headers).json()
        assert next(x for x in leaves if x["id"] == leave_id)["status"] == "CANCELLED"

    def test_manager_without_type_permission_cannot_approve_that_type(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
        db_session,
    ) -> None:
        """One approval type's permission must not authorize another type."""
        from app.modules.users.models import Permission, Role, RolePermission

        role = db_session.query(Role).filter(Role.code == "MANAGER").one()
        perm = db_session.query(Permission).filter(Permission.code == "expenses:approve").one()
        link = (
            db_session.query(RolePermission)
            .filter(RolePermission.role_id == role.id, RolePermission.permission_id == perm.id)
            .one()
        )
        db_session.delete(link)
        db_session.commit()
        try:
            expense_app = _submit_expense(client, mr_headers)
            tour_app = _submit_tour(client, mr_headers)
            assert _decide(client, mgr_headers, expense_app).status_code == 403
            assert _decide(client, mgr_headers, tour_app).status_code == 200
        finally:
            db_session.add(RolePermission(role_id=role.id, permission_id=perm.id))
            db_session.commit()

    def test_manager_loses_access_after_reassignment(
        self,
        client: TestClient,
        mr_headers: dict[str, str],
        mgr_headers: dict[str, str],
        admin_headers: dict[str, str],
        db_session,
    ) -> None:
        from app.modules.users.models import ManagerMRAssignment, User

        mr = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").one()
        mgr = db_session.query(User).filter(User.email == "manager@mediatehealthcare.com").one()
        app_id = _submit_tour(client, mr_headers)
        rows = (
            db_session.query(ManagerMRAssignment)
            .filter(
                ManagerMRAssignment.mr_id == mr.id,
                ManagerMRAssignment.manager_id == mgr.id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
            )
            .all()
        )
        for r in rows:
            r.is_active = False
        db_session.commit()
        try:
            assert _decide(client, mgr_headers, app_id).status_code == 404
        finally:
            for r in rows:
                r.is_active = True
            db_session.commit()
        assert _decide(client, mgr_headers, app_id).status_code == 200
