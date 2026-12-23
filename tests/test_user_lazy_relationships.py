"""P1-5: Role.permissions and User.territory_assignments load on access, not with every User.

Guards against both regressions: the cascade coming back (extra statements on every User load) and an
N+1 in list readers that rely on an explicit selectinload.
"""

from __future__ import annotations

from contextlib import contextmanager

from fastapi.testclient import TestClient
from sqlalchemy import event, text

from app.modules.users.models import User
from app.modules.users.repository import UserRepository
from tests.auth_helpers import sign_in
from tests.conftest import TestingSessionLocal as SessionLocal
from tests.conftest import test_engine

MR = "mr@mediatehealthcare.com"
MANAGER = "manager@mediatehealthcare.com"
ADMIN = "admin@mediatehealthcare.com"


@contextmanager
def _count_statements():
    seen: list[str] = []

    def _on(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    event.listen(test_engine, "before_cursor_execute", _on)
    try:
        yield seen
    finally:
        event.remove(test_engine, "before_cursor_execute", _on)


def test_loading_a_user_does_not_load_permissions_or_territory_assignments() -> None:
    with SessionLocal() as db, _count_statements() as seen:
        user = db.query(User).filter(User.email == MR).one()
        assert len(seen) == 1, seen  # users + role + employee_profile in one joined SELECT
        codes = {p.code for p in user.role.permissions}  # loads on access, inside the session
        assert len(seen) == 2
        expected = {
            r[0]
            for r in db.execute(
                text("SELECT p.code FROM permissions p JOIN role_permissions rp ON rp.permission_id = p.id "
                     "WHERE rp.role_id = :r"),
                {"r": user.role_id},
            )
        }
        assert codes == expected
        list(user.territory_assignments)
        assert len(seen) == 4  # + territory assignments, + the raw check above


def test_users_list_preloads_territory_assignments_no_n_plus_one() -> None:
    with SessionLocal() as db:
        users = UserRepository(db).list_users(skip=0, limit=100)
        assert len(users) > 1
        with _count_statements() as seen:
            for u in users:
                for ta in u.territory_assignments:
                    _ = ta.territory
        assert seen == []  # explicit selectinload on the list query, not one query per user


def test_permission_gates_still_work_per_role(client: TestClient) -> None:
    """require_permission (non-admins), navigation menu and the auth summary all read Role.permissions."""
    for email in (MR, MANAGER, ADMIN):
        token = sign_in(client, email, "x").json()["access_token"]
        h = {"Authorization": f"Bearer {token}"}
        me = client.get("/api/v1/auth/me", headers=h)
        assert me.status_code == 200, me.text
        menu = client.get("/api/v1/navigation/menu", headers=h)
        assert menu.status_code == 200, menu.text
    mr = {"Authorization": f"Bearer {sign_in(client, MR, 'x').json()['access_token']}"}
    assert client.get("/api/v1/users", headers=mr).status_code == 403  # still denied
    assert client.get("/api/v1/audit/logs", headers=mr).status_code == 403
