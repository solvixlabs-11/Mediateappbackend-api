"""Last Visit Information (visit form), plus the server-side guards on visit submission."""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.modules.dcr.models import DcrVisit
from tests.test_rbac_policy import PUNE, _assign, _create_user

TODAY = ist_today().isoformat()


def _doctor(client: TestClient, admin: dict[str, str], name: str = "Dr. Last Visit") -> int:
    res = client.post("/api/v1/customers/doctors", headers=admin, json={
        "full_name": name, "specialization": "General", "category": "A",
        "latitude": PUNE["latitude"], "longitude": PUNE["longitude"],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _chemist(client: TestClient, admin: dict[str, str]) -> int:
    res = client.post("/api/v1/customers/chemists", headers=admin, json={
        "shop_name": "Last Visit Chemist", "latitude": PUNE["latitude"], "longitude": PUNE["longitude"],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _stockist(client: TestClient, admin: dict[str, str]) -> int:
    res = client.post("/api/v1/customers/stockists", headers=admin, json={
        "agency_name": "Last Visit Stockist", "latitude": PUNE["latitude"], "longitude": PUNE["longitude"],
    })
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _visit(client: TestClient, headers: dict[str, str], ctype: str, cid: int, **extra):
    key = {"DOCTOR": "doctor_id", "CHEMIST": "chemist_id", "STOCKIST": "stockist_id"}[ctype]
    body = {
        "dcr_date": TODAY, "customer_type": ctype, key: cid,
        "latitude": PUNE["latitude"], "longitude": PUNE["longitude"], "location_accuracy": PUNE["accuracy"],
        "client_uuid": uuid.uuid4().hex, **extra,
    }
    return client.post("/api/v1/dcr/visits", headers=headers, json=body)


def _last(client: TestClient, headers: dict[str, str], ctype: str, cid: int):
    return client.get("/api/v1/dcr/last-visit", headers=headers, params={"customer_type": ctype, "customer_id": cid})


def test_last_visit_for_doctor_chemist_and_stockist(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    for ctype, make in (("DOCTOR", _doctor), ("CHEMIST", _chemist), ("STOCKIST", _stockist)):
        cid = make(client, mr)  # an MR only works with customers it created
        assert _last(client, mr, ctype, cid).json()["has_previous_visit"] is False
        res = _visit(client, mr, ctype, cid, remarks=f"{ctype} note",
                     post_call_analysis={"call_outcome": "HIGHLY_INTERESTED", "prescription_commitment": "HIGH"})
        assert res.status_code == 201, res.text
        body = _last(client, mr, ctype, cid).json()
        assert body["has_previous_visit"] is True
        assert body["visit_id"] == res.json()["id"] and body["customer_id"] == cid
        assert body["dcr_date"] == TODAY and body["status"] == "SUBMITTED"
        assert body["remarks"] == f"{ctype} note" and body["call_outcome"] == "HIGHLY_INTERESTED"
        assert body["visited_by"] is None  # an MR only ever sees their own visits


def test_customer_with_no_visit_returns_empty_state_not_an_error(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    res = _last(client, mr, "DOCTOR", _doctor(client, mr))
    assert res.status_code == 200
    assert res.json()["has_previous_visit"] is False
    assert res.json()["visit_id"] is None and res.json()["dcr_date"] is None


def test_latest_visit_wins_and_drafts_deleted_and_rejected_are_not_counted(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    doc = _doctor(client, mr)
    first = _visit(client, mr, "DOCTOR", doc, remarks="first").json()["id"]
    second = _visit(client, mr, "DOCTOR", doc, remarks="second").json()["id"]
    assert _last(client, mr, "DOCTOR", doc).json()["visit_id"] == second

    def _mark(visit_id: int, **fields) -> None:
        v = db_session.get(DcrVisit, visit_id)
        for k, val in fields.items():
            setattr(v, k, val)
        db_session.commit()

    _mark(second, status="DRAFT")  # a draft is not a previous visit
    assert _last(client, mr, "DOCTOR", doc).json()["visit_id"] == first
    _mark(second, status="SUBMITTED", deleted_at=dt.datetime.utcnow())  # soft-deleted
    assert _last(client, mr, "DOCTOR", doc).json()["visit_id"] == first
    _mark(first, status="REJECTED")
    assert _last(client, mr, "DOCTOR", doc).json()["has_previous_visit"] is False


def test_last_visit_respects_user_and_manager_scope(client: TestClient, admin_headers: dict[str, str]) -> None:
    mgr_id, _, mgr = _create_user(client, admin_headers, "MANAGER")
    other_mgr_id, _, other_mgr = _create_user(client, admin_headers, "MANAGER")
    mr_id, _, mr = _create_user(client, admin_headers, "MR")
    other_id, _, other_mr = _create_user(client, admin_headers, "MR")
    _assign(client, admin_headers, mr_id, mgr_id)
    _assign(client, admin_headers, other_id, other_mgr_id)
    doc, other_doc = _doctor(client, mr, "Dr. Mine"), _doctor(client, other_mr, "Dr. Theirs")
    mine = _visit(client, mr, "DOCTOR", doc).json()["id"]
    theirs = _visit(client, other_mr, "DOCTOR", other_doc).json()["id"]

    assert _last(client, mr, "DOCTOR", doc).json()["visit_id"] == mine            # MR: own customer, own visit
    assert _last(client, other_mr, "DOCTOR", other_doc).json()["visit_id"] == theirs
    seen = _last(client, mgr, "DOCTOR", doc).json()
    assert seen["visit_id"] == mine and seen["visited_by"]                         # Manager: own team, sees who
    assert _last(client, other_mgr, "DOCTOR", other_doc).json()["visit_id"] == theirs
    # nobody can look up a customer outside their own scope, not even in the same company
    assert _last(client, mr, "DOCTOR", other_doc).status_code == 403
    assert _last(client, mgr, "DOCTOR", other_doc).status_code == 403
    assert _last(client, other_mgr, "DOCTOR", doc).status_code == 403
    assert _last(client, admin_headers, "DOCTOR", doc).json()["visit_id"] == mine
    assert _last(client, admin_headers, "DOCTOR", other_doc).json()["visit_id"] == theirs


def test_last_visit_validation_and_unknown_customer(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    assert _last(client, mr, "DOCTOR", 999999).status_code == 404
    assert client.get("/api/v1/dcr/last-visit", headers=mr, params={"customer_type": "PLANET", "customer_id": 1}).status_code == 422
    assert client.get("/api/v1/dcr/last-visit", params={"customer_type": "DOCTOR", "customer_id": 1}).status_code in (401, 403)


def test_mr_cannot_choose_the_visit_date_or_time(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    doc = _doctor(client, mr)
    old = (ist_today() - dt.timedelta(days=30)).isoformat()
    refused = _visit(client, mr, "DOCTOR", doc, dcr_date=old)
    assert refused.status_code == 422 and refused.headers.get("X-Error-Code") == "VISIT_DATE_NOT_TODAY"
    ok = _visit(client, mr, "DOCTOR", doc, call_time="2020-01-01T10:00:00")  # a forged time is ignored
    assert ok.status_code == 201
    assert not ok.json()["call_time"].startswith("2020-01-01")


def test_visit_for_unknown_customer_is_refused_and_retry_is_idempotent(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    assert _visit(client, mr, "DOCTOR", 999999).status_code == 404
    doc = _doctor(client, mr)
    key = uuid.uuid4().hex
    a = _visit(client, mr, "DOCTOR", doc, client_uuid=key)
    b = _visit(client, mr, "DOCTOR", doc, client_uuid=key)  # network retry
    assert a.status_code == 201 and b.json()["id"] == a.json()["id"]


def test_visit_list_can_be_filtered_by_customer_and_hides_soft_deleted(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    doc_a = _doctor(client, mr, "Dr. A")
    doc_b = _doctor(client, mr, "Dr. B")
    a1 = _visit(client, mr, "DOCTOR", doc_a).json()["id"]
    a2 = _visit(client, mr, "DOCTOR", doc_a).json()["id"]
    b1 = _visit(client, mr, "DOCTOR", doc_b).json()["id"]
    ids = {v["id"] for v in client.get("/api/v1/dcr/visits", headers=mr, params={"doctor_id": doc_a}).json()}
    assert ids == {a1, a2} and b1 not in ids
    deleted = db_session.get(DcrVisit, a2)
    deleted.deleted_at = dt.datetime.utcnow()
    db_session.commit()
    ids = {v["id"] for v in client.get("/api/v1/dcr/visits", headers=mr, params={"doctor_id": doc_a}).json()}
    assert ids == {a1}
    assert client.get("/api/v1/dcr/visits", headers=mr, params={"doctor_id": 0}).status_code == 422
