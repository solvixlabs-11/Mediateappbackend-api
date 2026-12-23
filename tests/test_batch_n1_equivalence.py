"""Batched (N+1-free) read paths must return exactly what the per-row originals return.

Covers the Batch 2 performance changes: hierarchy statuses, holiday lookup for reports,
approvals pending-count and the pre-loaded list endpoints.
"""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from app.modules.hierarchy.service import HierarchyService
from app.modules.holidays.models import Holiday
from app.modules.tourplan.calendar_rules import holidays_for, holidays_for_many
from app.modules.users.models import User
from tests.conftest import TestingSessionLocal as SessionLocal
from tests.test_hierarchy import (  # noqa: F401
    ADMIN,
    MANAGER,
    MR1,
    MR2,
    URL,
    _h,
    _setup_team,
    _uid,
    isolate,
)


def test_hierarchy_batched_statuses_match_status_for(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    _setup_team(client, admin)  # manager + MR1 mapped; MR2 left pending
    with SessionLocal() as db:
        users = db.query(User).filter(User.is_active == True).all()  # noqa: E712
        svc = HierarchyService(db)
        batched = svc._statuses(users)
        for u in users:
            assert batched[u.id].model_dump() == svc.status_for(u).model_dump(), u.email


def test_hierarchy_mapping_list_matches_single_row_responses(client: TestClient) -> None:
    admin = _h(client, ADMIN)
    _setup_team(client, admin)
    page = client.get(f"{URL}/mappings", params={"status": "all"}, headers=admin)
    assert page.status_code == 200
    items = page.json()["items"]
    assert items
    for item in items:
        one = client.get(f"{URL}/mappings/{item['id']}", headers=admin)
        assert one.status_code == 200
        assert one.json() == item
    # pending/tree still list MR2 as pending, with the per-user reasons
    pending = client.get(f"{URL}/pending", headers=admin).json()
    mr2 = next((p for p in pending if p["user_id"] == _uid(MR2)), None)
    assert mr2 is not None and "NO_TERRITORY" in mr2["reasons"]


def test_holidays_for_many_matches_holidays_for() -> None:
    today = date.today()
    with SessionLocal() as db:
        added = [
            Holiday(holiday_date=today.replace(day=1), name="Batch Test B", holiday_type="NATIONAL"),
            Holiday(holiday_date=today.replace(day=1), name="Batch Test A", holiday_type="NATIONAL"),
        ]
        db.add_all(added)
        db.commit()
        try:
            ids = [u.id for u in db.query(User).all()]
            many = holidays_for_many(db, ids, today.year, today.month)
            for uid in ids:
                assert many[uid] == holidays_for(db, uid, today.year, today.month)
            assert holidays_for_many(db, [], today.year, today.month) == {}
        finally:
            for h in added:
                db.delete(h)
            db.commit()


def test_pending_count_matches_pending_inbox(client: TestClient) -> None:
    for email in (ADMIN, MANAGER, MR1, MR2):
        h = _h(client, email)
        inbox = client.get("/api/v1/approvals/inbox", headers=h)
        count = client.get("/api/v1/approvals/pending-count", headers=h)
        assert inbox.status_code == 200 and count.status_code == 200
        assert count.json()["pending_count"] == len(inbox.json()), email
