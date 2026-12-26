"""Tests for What's New (read-only release notes)."""

from fastapi.testclient import TestClient

from app.main import app
from tests.auth_helpers import sign_in

client = TestClient(app)


def get_auth_token(email: str = "admin@mediatehealthcare.com", password: str = "Admin@123") -> str:
    res = sign_in(client, email, password)
    assert res.status_code == 200, f"Login failed: {res.text}"
    return res.json()["access_token"]


def test_release_notes_are_readable_and_read_only():
    headers = {"Authorization": f"Bearer {get_auth_token()}"}

    res = client.get("/api/v1/releases", headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["total"] >= 3
    note = res.json()["items"][0]

    latest = client.get("/api/v1/releases/latest", headers=headers)
    assert latest.status_code == 200, latest.text
    assert "version" in latest.json()

    # Releases are managed through /app-version; history cannot be edited or deleted here, not even by an Admin
    assert client.post("/api/v1/releases", headers=headers, json={}).status_code == 405
    assert client.put(f"/api/v1/releases/{note['id']}", headers=headers, json={}).status_code == 405
    assert client.delete(f"/api/v1/releases/{note['id']}", headers=headers).status_code == 405
    assert client.get(f"/api/v1/releases/{note['id']}", headers=headers).json() == note
