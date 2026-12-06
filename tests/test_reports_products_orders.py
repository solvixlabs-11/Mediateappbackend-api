"""Automated integration tests for Reports Dashboard."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.auth_helpers import sign_in


def get_auth_token(client: TestClient, role: str) -> str:
    """Helper to acquire JWT bearer token for role."""
    creds = {
        "admin": ("admin@mediatehealthcare.com", "Admin@123"),
        "manager": ("manager@mediatehealthcare.com", "Manager@123"),
        "mr": ("mr@mediatehealthcare.com", "Mr@123"),
    }
    email, password = creds[role]
    resp = sign_in(client, email, password)
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def test_reports_endpoint(client: TestClient) -> None:
    """Test /api/v1/reports endpoint returns valid KPIs, leaderboard, and coverage."""
    mr_token = get_auth_token(client, "mr")
    mgr_token = get_auth_token(client, "manager")
    admin_token = get_auth_token(client, "admin")

    for token in [mr_token, mgr_token, admin_token]:
        resp = client.get("/api/v1/reports/dashboard", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert "summary" in data
        assert "mr_performances" in data
        assert "customer_coverage" in data

        summary = data["summary"]
        assert "total_calls" in summary
        assert "doctor_calls" in summary
        assert "total_pob" not in summary
        assert "average_calls_per_day" in summary
