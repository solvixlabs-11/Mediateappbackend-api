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
