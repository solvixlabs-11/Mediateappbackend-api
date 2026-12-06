"""Tests for authentication and session lifecycle."""

from fastapi.testclient import TestClient

from tests.auth_helpers import create_account, sign_in


def test_login_success_mr(client: TestClient) -> None:
    """Ensure MR user can log in and receives access & refresh tokens."""
    res = sign_in(client, "mr@mediatehealthcare.com", "Mr@123")
    assert res.status_code == 200
    data = res.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "Bearer"
    assert data["user"]["role"] == "MR"
    assert "dcr:write" in data["user"]["permissions"]


def test_login_invalid_credentials(client: TestClient) -> None:
    """Wrong mobile for a valid code and an unknown code are the same generic 401."""
    wrong_mobile = client.post("/api/v1/auth/login", json={"reg_code": "MED991", "mobile": "7999999990"})
    unknown_code = client.post("/api/v1/auth/login", json={"reg_code": "MED98765", "mobile": "7999999990"})
    assert wrong_mobile.status_code == unknown_code.status_code == 401
    assert wrong_mobile.json()["detail"] == unknown_code.json()["detail"]
    assert "Invalid registration code or mobile number" in wrong_mobile.json()["detail"]


def test_login_repeated_failures_temporarily_lock_account(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    """Repeated failures lock only that account for a short time; other accounts are unaffected."""
    email = "lockout.test@mediatehealthcare.com"
    created = create_account(client, admin_headers, email, "MANAGER", full_name="Lockout Tester")
    assert created.status_code == 201, created.text
    code = created.json()["reg_code"]

    for _ in range(5):
        res = client.post("/api/v1/auth/login", json={"reg_code": code, "mobile": "7999999991"})
        assert res.status_code == 401

    # Even the correct mobile is refused while locked (429, no information about validity)
    locked = sign_in(client, email)
    assert locked.status_code == 429

    # A different account is not affected
    other = sign_in(client, "admin@mediatehealthcare.com")
    assert other.status_code == 200


def test_token_refresh_rotation(client: TestClient) -> None:
    """Ensure token refresh rotates the refresh token and returns new pair."""
    login_res = sign_in(client, "admin@mediatehealthcare.com", "Admin@123")
    assert login_res.status_code == 200
    old_refresh = login_res.json()["refresh_token"]

    # Refresh
    refresh_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": old_refresh},
    )
    assert refresh_res.status_code == 200
    new_data = refresh_res.json()
    assert new_data["refresh_token"] != old_refresh
    assert "access_token" in new_data

    # Reuse detection: attempting to reuse old_refresh must be rejected and revoke family
    reuse_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": old_refresh},
    )
    assert reuse_res.status_code == 401
    assert "reuse detected" in reuse_res.json()["detail"].lower()


def test_auth_me_endpoint(client: TestClient) -> None:
    """Ensure /auth/me returns current user identity with valid Bearer token."""
    login_res = sign_in(client, "admin@mediatehealthcare.com", "Admin@123")
    access_token = login_res.json()["access_token"]

    me_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert me_res.status_code == 200
    user_data = me_res.json()
    assert user_data["email"] == "admin@mediatehealthcare.com"
    assert user_data["role"] == "ADMIN"
    # Admin has all permissions
    assert len(user_data["permissions"]) > 0


def test_logout(client: TestClient) -> None:
    """Ensure logout invalidates session."""
    login_res = sign_in(client, "mr@mediatehealthcare.com", "Mr@123")
    access_token = login_res.json()["access_token"]
    refresh_token = login_res.json()["refresh_token"]

    logout_res = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": refresh_token},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert logout_res.status_code == 200

    # Refreshing with the logged-out token should fail
    refresh_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_res.status_code == 401


def test_logout_all(client: TestClient) -> None:
    """Ensure logout-all revokes all sessions for the user."""
    login_res = sign_in(client, "mr@mediatehealthcare.com", "Mr@123")
    access_token = login_res.json()["access_token"]
    refresh_token = login_res.json()["refresh_token"]

    logout_all_res = client.post(
        "/api/v1/auth/logout-all",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert logout_all_res.status_code == 200

    # Token refresh should now fail
    refresh_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_res.status_code == 401


def test_get_auth_config(client: TestClient) -> None:
    """Ensure /auth/config returns dynamic roles and no credentials."""
    res = client.get("/api/v1/auth/config")
    assert res.status_code == 200
    data = res.json()
    assert "roles" in data
    assert "MR" in data["roles"]
    assert "MANAGER" in data["roles"]
    assert "ADMIN" in data["roles"]
    assert "demo_accounts" not in data  # no credentials or demo hints are ever published
