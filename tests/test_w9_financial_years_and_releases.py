"""Tests for App Releases (What's New)."""

from fastapi.testclient import TestClient

from app.main import app
from tests.auth_helpers import sign_in

client = TestClient(app)


def get_auth_token(email: str = "admin@mediatehealthcare.com", password: str = "Admin@123") -> str:
    res = sign_in(client, email, password)
    assert res.status_code == 200, f"Login failed: {res.text}"
    return res.json()["access_token"]


def test_app_releases_lifecycle():
    token = get_auth_token()
    headers = {"Authorization": f"Bearer {token}"}

    # 1. List releases
    res = client.get("/api/v1/releases", headers=headers)
    assert res.status_code == 200, res.text
    data = res.json()
    assert "items" in data
    assert data["total"] >= 3

    # 2. Get latest release
    res_latest = client.get("/api/v1/releases/latest", headers=headers)
    assert res_latest.status_code == 200, res_latest.text
    latest = res_latest.json()
    assert latest is not None
    assert "version" in latest

    # 3. Create new release
    rel_payload = {
        "version": "v2.3.0-TEST",
        "title": "Corporate Fiscal Governance & What's New Releases",
        "release_date": "2026-11-22",
        "release_type": "WEB_UPDATE",
        "summary": "Introduced Financial Year master and in-app system changelog engine.",
        "highlights": [
            "Corporate fiscal year administration",
            "Live in-app changelogs and mobile release updates",
        ],
        "target_audience": "ALL",
        "is_published": True,
    }
    res_create = client.post("/api/v1/releases", headers=headers, json=rel_payload)
    assert res_create.status_code == 201, res_create.text
    created = res_create.json()
    assert created["version"] == "v2.3.0-TEST"
    assert len(created["highlights"]) == 2

    # 4. Update release
    res_update = client.put(
        f"/api/v1/releases/{created['id']}",
        headers=headers,
        json={"title": "Updated Title for v2.3.0-TEST"},
    )
    assert res_update.status_code == 200, res_update.text
    assert res_update.json()["title"] == "Updated Title for v2.3.0-TEST"

    # 5. Delete release
    res_delete = client.delete(f"/api/v1/releases/{created['id']}", headers=headers)
    assert res_delete.status_code == 204, res_delete.text

    # Verify deleted release is omitted from list
    res_after = client.get("/api/v1/releases", headers=headers)
    assert all(r["id"] != created["id"] for r in res_after.json()["items"])
