"""P1-6: a write request authenticates once (gate + endpoint share the result), with the same outcomes.

The RBAC gate (``core.rbac.enforce_role_policy``) and the endpoint's own ``Depends(get_current_user)`` used to
run the full token/session/user check twice on every POST/PUT/PATCH/DELETE.
"""

from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import event

from tests.auth_helpers import sign_in
from tests.conftest import TestingSessionLocal as SessionLocal
from tests.conftest import test_engine

MR = "mr@mediatehealthcare.com"
MANAGER = "manager@mediatehealthcare.com"
ADMIN = "admin@mediatehealthcare.com"


@contextmanager
def _statements():
    seen: list[str] = []

    def _on(conn, cursor, statement, params, context, executemany):
        seen.append(" ".join(statement.split()).lower())

    event.listen(test_engine, "before_cursor_execute", _on)
    try:
        yield seen
    finally:
        event.remove(test_engine, "before_cursor_execute", _on)


def _session_checks(seen: list[str]) -> int:
    """The per-request session-revocation lookup that get_current_user runs (one per authentication)."""
    return sum(1 for s in seen if s.startswith("select") and "from refresh_tokens" in s and "family_id" in s)


def _h(client: TestClient, email: str) -> dict[str, str]:
    res = sign_in(client, email, "x")
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_write_requests_authenticate_once_for_every_role(client: TestClient) -> None:
    for email in (MR, MANAGER, ADMIN):
        h = _h(client, email)
        with _statements() as seen:
            res = client.post("/api/v1/notifications/read-all", headers=h)
        assert res.status_code == 200, res.text
        assert _session_checks(seen) == 1, (email, _session_checks(seen))


def test_read_requests_still_authenticate_once(client: TestClient) -> None:
    h = _h(client, MR)
    with _statements() as seen:
        assert client.get("/api/v1/notifications", headers=h).status_code == 200
    assert _session_checks(seen) == 1


def test_gate_outcomes_unchanged(client: TestClient) -> None:
    mr = _h(client, MR)
    # write outside the MR allow-list: still 403 from the gate
    assert client.post("/api/v1/users", headers=mr, json={}).status_code == 403
    # no token on a write: 401 (gate) ; bad token: 401
    assert client.post("/api/v1/notifications/read-all").status_code == 401
    bad = {"Authorization": "Bearer not-a-token"}
    assert client.post("/api/v1/notifications/read-all", headers=bad).status_code == 401
    # public GET still needs no token
    assert client.get("/api/v1/auth/config").status_code == 200


def test_revoked_session_is_rejected_on_the_next_write(client: TestClient) -> None:
    """Nothing is cached across requests: revoking the session blocks the very next write."""
    h = _h(client, MR)
    assert client.post("/api/v1/notifications/read-all", headers=h).status_code == 200
    from app.modules.auth.models import RefreshToken
    from app.modules.users.models import User

    with SessionLocal() as db:
        uid = db.query(User.id).filter(User.email == MR).scalar()
        db.query(RefreshToken).filter(RefreshToken.user_id == uid).update({"is_revoked": True})
        db.commit()
    res = client.post("/api/v1/notifications/read-all", headers=h)
    assert res.status_code == 401, res.text
