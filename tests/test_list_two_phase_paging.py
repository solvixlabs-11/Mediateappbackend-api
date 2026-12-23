"""Two-phase paging (ids first, then rows) for follow-ups and the audit trail.

Both lists used to sort and page wide rows in one statement, which made SQL Server wait ~25 s for a memory
grant. They now page the id column first and load the page's rows by primary key; these tests pin the
behaviour that must not change: filters, order, paging, totals and the response fields.
"""

import datetime as dt
import uuid

import pytest
from sqlalchemy.orm import Session

from app.modules.audit import service as audit_service
from app.modules.audit.service import AuditService
from app.modules.common.models import AuditLog
from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.dcr.models import FollowUp
from app.modules.dcr.repository import DcrRepository
from app.modules.dcr.service import DcrService
from app.modules.users.models import User


def _tag() -> str:
    return uuid.uuid4().hex[:8].upper()


@pytest.fixture
def two_users(db_session: Session) -> tuple[int, int]:
    ids = [u.id for u in db_session.query(User).order_by(User.id).limit(2).all()]
    assert len(ids) == 2
    return ids[0], ids[1]


def _follow_ups(db: Session, user_id: int, other_user_id: int) -> dict[str, FollowUp]:
    t = _tag()
    doctor = Doctor(code=f"D{t}", full_name=f"Dr Two Phase {t}")
    chemist = Chemist(code=f"C{t}", shop_name=f"Chem {t}")
    hospital = Hospital(code=f"H{t}", name=f"Hosp {t}")
    stockist = Stockist(code=f"S{t}", agency_name=f"Stock {t}")
    db.add_all([doctor, chemist, hospital, stockist])
    db.flush()
    today = dt.date.today()

    def fu(title, due, status="PENDING", **customer):
        row = FollowUp(user_id=user_id, customer_type="DOCTOR", due_date=due, title=title, status=status, **customer)
        db.add(row)
        return row

    rows = {
        "late_doctor": fu("late doctor", today - dt.timedelta(days=3), doctor_id=doctor.id),
        "same_day_a": fu("same day a", today + dt.timedelta(days=1), chemist_id=chemist.id),
        "same_day_b": fu("same day b", today + dt.timedelta(days=1), hospital_id=hospital.id),
        "done": fu("done", today - dt.timedelta(days=1), status="COMPLETED", stockist_id=stockist.id),
        "no_customer": fu("no customer", today + dt.timedelta(days=5)),
    }
    db.add(FollowUp(user_id=other_user_id, customer_type="DOCTOR", due_date=today, title="someone else"))
    db.commit()
    return rows


def test_follow_ups_order_filters_paging_and_names(db_session: Session, two_users: tuple[int, int]) -> None:
    uid, other = two_users
    db_session.query(FollowUp).filter(FollowUp.user_id.in_([uid, other])).delete()
    rows = _follow_ups(db_session, uid, other)
    repo = DcrRepository(db_session)

    listed = repo.list_follow_ups(user_id=uid)
    expected = ["late doctor", "done", "same day a", "same day b", "no customer"]  # due date, then id
    assert [f.title for f in listed] == expected
    assert all(f.user_id == uid for f in listed)  # never another user's follow-ups

    # paging walks the same order without gaps or repeats
    paged = [f.title for skip in range(0, 5, 2) for f in repo.list_follow_ups(user_id=uid, skip=skip, limit=2)]
    assert paged == expected
    assert repo.list_follow_ups(user_id=uid, skip=50) == []

    assert [f.title for f in repo.list_follow_ups(user_id=uid, status="COMPLETED")] == ["done"]
    assert [f.title for f in repo.list_follow_ups(user_id=uid, overdue_only=True)] == ["late doctor"]

    # the response still names the customer of each type
    svc = DcrService(db_session)
    names = {r.title: r.customer_name for r in (svc._map_follow_up_response(f) for f in listed)}
    assert names["late doctor"] == rows["late_doctor"].doctor.full_name
    assert names["same day a"] == rows["same_day_a"].chemist.shop_name
    assert names["same day b"] == rows["same_day_b"].hospital.name
    assert names["done"] == rows["done"].stockist.agency_name
    assert names["no customer"] is None


def test_follow_ups_endpoint_returns_own_rows(client, mr_headers) -> None:
    res = client.get("/api/v1/dcr/follow-ups", headers=mr_headers)
    assert res.status_code == 200
    body = res.json()
    assert isinstance(body, list)
    for item in body:
        assert {"id", "user_id", "customer_name", "due_date", "title", "status", "priority"} <= item.keys()


def _audit_rows(db: Session, module: str) -> list[AuditLog]:
    base = dt.datetime(2026, 1, 1, 12, 0, 0)
    rows = []
    for i in range(12):
        # pairs share a timestamp so the id tie-breaker is exercised
        rows.append(
            AuditLog(module=module, action="UPDATE" if i % 3 else "DELETE", summary=f"row {i}",
                     details=f"details {i} " + "x" * 200, before_json='{"a": 1}', after_json='{"a": 2}',
                     created_at=base + dt.timedelta(minutes=i // 2))
        )
    db.add_all(rows)
    db.commit()
    return rows


def test_audit_list_order_totals_filters_and_chunking(db_session: Session, monkeypatch) -> None:
    module = f"TP_{_tag()}"
    rows = _audit_rows(db_session, module)
    svc = AuditService(db_session)
    expected = [r.id for r in sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)]

    total, page = svc.list_logs(module=module, page=1, page_size=50)
    assert total == 12
    assert [r.id for r in page] == expected
    assert page[0].details.startswith("details") and page[0].before_json and page[0].after_json  # full rows

    walked = [r.id for p in range(1, 4) for r in svc.list_logs(module=module, page=p, page_size=5)[1]]
    assert walked == expected
    assert svc.list_logs(module=module, page=9, page_size=5) == (12, [])

    total, deletes = svc.list_logs(module=module, action="DELETE")
    assert total == 4 and all(r.action == "DELETE" for r in deletes)
    total, found = svc.list_logs(module=module, search="details 7")
    assert total == 1 and found[0].summary == "row 7"

    # large pages (the export asks for 5,000) are loaded in chunks and keep their order
    monkeypatch.setattr(audit_service, "_ID_CHUNK", 5)
    assert [r.id for r in svc.list_logs(module=module, page=1, page_size=5000)[1]] == expected


def test_audit_logs_endpoint_shape_and_access(client, admin_headers, mr_headers) -> None:
    res = client.get("/api/v1/audit/logs?page=1&page_size=5", headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert {"total", "page", "page_size", "items"} <= body.keys()
    assert body["page"] == 1 and body["page_size"] == 5 and len(body["items"]) <= 5
    for item in body["items"]:
        assert {"id", "module", "action", "details", "before_json", "after_json", "created_at"} <= item.keys()
    assert client.get("/api/v1/audit/logs", headers=mr_headers).status_code == 403
