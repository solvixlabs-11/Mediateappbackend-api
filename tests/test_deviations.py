"""Route deviations: MR submits, own-team manager / admin decides, scoping and validation."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.modules.masters.models import City, State


def _city_id() -> int:
    db = next(app.dependency_overrides[get_db]())
    try:
        city = db.query(City).first()
        if city is None:
            st = db.query(State).first() or State(name="TS", code="TS")
            db.add(st)
            db.flush()
            city = City(state_id=st.id, name="Testville")
            db.add(city)
            db.commit()
        return city.id
    finally:
        db.close()


def _submit(client: TestClient, headers, day: str, **over):
    body = {"deviation_date": day, "city_id": _city_id(), "reason": "Clinic moved", **over}
    return client.post("/api/v1/deviations", headers=headers, json=body)


def test_mr_submits_and_sees_own(client: TestClient, mr_headers) -> None:
    res = _submit(client, mr_headers, "2031-01-05")
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["status"] == "SUBMITTED" and body["city_name"]
    ids = {d["id"] for d in client.get("/api/v1/deviations", headers=mr_headers).json()}
    assert body["id"] in ids


def test_requires_a_location_and_rejects_unknown(client: TestClient, mr_headers) -> None:
    empty = client.post("/api/v1/deviations", headers=mr_headers, json={"deviation_date": "2031-01-06"})
    assert empty.status_code == 400
    bad = client.post(
        "/api/v1/deviations", headers=mr_headers, json={"deviation_date": "2031-01-06", "city_id": 999999}
    )
    assert bad.status_code == 400


def test_one_open_deviation_per_day(client: TestClient, mr_headers) -> None:
    assert _submit(client, mr_headers, "2031-01-07").status_code == 201
    assert _submit(client, mr_headers, "2031-01-07").status_code == 409


def test_mr_cannot_decide(client: TestClient, mr_headers) -> None:
    d = _submit(client, mr_headers, "2031-01-08").json()
    assert client.post(f"/api/v1/deviations/{d['id']}/approve", headers=mr_headers).status_code == 403
    r = client.post(f"/api/v1/deviations/{d['id']}/reject", headers=mr_headers, json={"remarks": "x"})
    assert r.status_code == 403


def test_manager_approves_then_conflict(client: TestClient, mr_headers, mgr_headers) -> None:
    d = _submit(client, mr_headers, "2031-01-09").json()
    ok = client.post(f"/api/v1/deviations/{d['id']}/approve", headers=mgr_headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "APPROVED" and ok.json()["decided_by_name"]
    again = client.post(f"/api/v1/deviations/{d['id']}/approve", headers=mgr_headers)
    assert again.status_code == 409


def test_reject_needs_reason(client: TestClient, mr_headers, admin_headers) -> None:
    d = _submit(client, mr_headers, "2031-01-10").json()
    no = client.post(f"/api/v1/deviations/{d['id']}/reject", headers=admin_headers, json={})
    assert no.status_code == 400
    ok = client.post(f"/api/v1/deviations/{d['id']}/reject", headers=admin_headers, json={"remarks": "Not needed"})
    assert ok.status_code == 200 and ok.json()["status"] == "REJECTED"
    # A rejected day can be requested again.
    assert _submit(client, mr_headers, "2031-01-10").status_code == 201


def test_admin_sees_all_and_status_filter(client: TestClient, mr_headers, admin_headers) -> None:
    d = _submit(client, mr_headers, "2031-01-11").json()
    rows = client.get("/api/v1/deviations", headers=admin_headers, params={"status": "SUBMITTED"}).json()
    assert d["id"] in {r["id"] for r in rows}
    assert all(r["status"] == "SUBMITTED" for r in rows)


def test_mr_cannot_list_managers_or_user_summary(client: TestClient, mr_headers, mgr_headers, admin_headers) -> None:
    """Regression: any MR could read every manager's email/phone and company-wide user counts."""
    for path in ("/api/v1/users/managers", "/api/v1/users/summary"):
        assert client.get(path, headers=mr_headers).status_code == 403
        assert client.get(path, headers=mgr_headers).status_code == 200
        assert client.get(path, headers=admin_headers).status_code == 200


def test_api_responses_are_not_cacheable(client: TestClient, mr_headers) -> None:
    """Regression: only /auth/* had Cache-Control: no-store; per-user data could be cached."""
    for path in ("/api/v1/deviations", "/api/v1/leaves", "/api/v1/dcr/visits"):
        res = client.get(path, headers=mr_headers)
        assert res.headers.get("cache-control") == "no-store", path


def test_duplicate_master_code_is_conflict_not_500(client: TestClient, admin_headers) -> None:
    """Regression: renaming a state to another state's code raised an unhandled IntegrityError (HTTP 500)."""
    states = client.get("/api/v1/masters/states", headers=admin_headers).json()
    if len(states) < 2:
        for code, name in (("T1", "Tstate1"), ("T2", "Tstate2")):
            client.post("/api/v1/masters/states", headers=admin_headers, json={"name": name, "code": code})
        states = client.get("/api/v1/masters/states", headers=admin_headers).json()
    first, second = states[0], states[1]
    res = client.put(
        f"/api/v1/masters/states/{first['id']}",
        headers=admin_headers,
        json={"name": first["name"], "code": second["code"]},
    )
    assert res.status_code == 409, res.text
    assert res.json()["code"] == "CONFLICT"


def test_client_uuid_replay_never_returns_another_users_record(
    client: TestClient, mr_headers, admin_headers
) -> None:
    """Regression: replaying a client_uuid returned the *other* user's record (reason leaked)."""
    import uuid

    from tests.test_security_phase1 import _create_user

    _, _, other_mr = _create_user(client, admin_headers, "MR")
    key = uuid.uuid4().hex

    def leave(day: str, reason: str):
        return {
            "leave_type": "CASUAL",
            "start_date": day,
            "end_date": day,
            "days_count": 1.0,
            "reason": reason,
            "client_uuid": key,
        }

    own = client.post("/api/v1/leaves", headers=mr_headers, json=leave("2031-02-04", "private"))
    assert own.status_code == 201, own.text
    # The owner replaying the same key still gets the same record (idempotency is preserved).
    again = client.post("/api/v1/leaves", headers=mr_headers, json=leave("2031-02-04", "private"))
    assert again.json()["id"] == own.json()["id"]
    # Someone else using that key must never see it.
    other = client.post("/api/v1/leaves", headers=other_mr, json=leave("2031-02-05", "other reason"))
    assert "private" not in other.text
    assert other.status_code == 409, other.text


def test_user_list_query_count_does_not_scale_with_rows(client: TestClient, admin_headers) -> None:
    """Regression (N+1): /users ran ~3 extra queries per user (137 statements for 40 users)."""
    from sqlalchemy import event

    from tests.conftest import test_engine
    from tests.test_security_phase1 import _create_user

    for _ in range(6):
        _create_user(client, admin_headers, "MR")

    def statements(page_size: int) -> int:
        seen: list[str] = []

        def count(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
            seen.append(statement)

        event.listen(test_engine, "before_cursor_execute", count)
        try:
            res = client.get("/api/v1/users", headers=admin_headers, params={"page_size": page_size})
        finally:
            event.remove(test_engine, "before_cursor_execute", count)
        assert res.status_code == 200
        return len(seen)

    one, many = statements(1), statements(8)
    assert many - one <= 3, f"query count grows with rows: {one} -> {many}"


def test_audit_trail_shows_who_performed_each_action(client: TestClient, admin_headers) -> None:
    """Regression: user_name was always null because the router read a relationship that does not exist."""
    res = client.get("/api/v1/audit/logs", headers=admin_headers, params={"page_size": 50})
    assert res.status_code == 200
    with_user = [row for row in res.json()["items"] if row["user_id"] is not None]
    assert with_user, "expected at least one audit row with a user"
    assert all(row["user_name"] for row in with_user)
    one = client.get(f"/api/v1/audit/logs/{with_user[0]['id']}", headers=admin_headers).json()
    assert one["user_name"]
