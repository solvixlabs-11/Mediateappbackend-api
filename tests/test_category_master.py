"""Category Master: seed, idempotency, CRUD, duplicate names, delete safety and Admin-only writes."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.modules.customers.models import Doctor
from app.modules.masters.models import MasterItem
from app.modules.masters.seed import seed_masters
from seed import seed_categories
from tests.conftest import TestingSessionLocal
from tests.test_masters import get_token

FIVE = ["EVENING", "GYN", "MORNING", "N", "PHY"]
URL = "/api/v1/masters"


def _names(db) -> list[str]:
    rows = (
        db.query(MasterItem)
        .filter(MasterItem.type == "CUSTOMER_CATEGORY", MasterItem.is_deleted.is_(False))
        .order_by(MasterItem.sort_order, MasterItem.id)
        .all()
    )
    return [r.name for r in rows]


def _items(res) -> list[dict]:
    body = res.json()
    return body["items"] if isinstance(body, dict) else body


def test_empty_start_seeds_exactly_five_and_is_idempotent() -> None:
    import app.db  # noqa: F401  (registers every model)

    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with sessionmaker(bind=engine)() as db:
        assert _names(db) == []
        seed_masters(db)
        db.commit()
        assert _names(db) == FIVE
        ids = {r.code: r.id for r in db.query(MasterItem).filter(MasterItem.type == "CUSTOMER_CATEGORY")}
        for _ in range(2):  # run both seed paths repeatedly
            seed_masters(db)
            seed_categories.run(db)
            db.commit()
        assert _names(db) == FIVE
        assert {r.code: r.id for r in db.query(MasterItem).filter(MasterItem.type == "CUSTOMER_CATEGORY")} == ids
    engine.dispose()


def test_seeded_categories_listed_by_api(client: TestClient) -> None:
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    res = client.get(f"{URL}?type=CUSTOMER_CATEGORY", headers=h)
    assert res.status_code == 200
    assert set(FIVE) <= {i["name"] for i in _items(res)}


def test_crud_duplicates_and_delete_safety(client: TestClient) -> None:
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    created = client.post(f"{URL}?type=CUSTOMER_CATEGORY", json={"name": "Weekend Slot", "type": "CUSTOMER_CATEGORY"}, headers=h)
    assert created.status_code == 201, created.text
    cat = created.json()

    # duplicate names (any case) are refused on create and on rename
    dup = client.post(f"{URL}?type=CUSTOMER_CATEGORY", json={"name": "weekend slot", "type": "CUSTOMER_CATEGORY"}, headers=h)
    assert dup.status_code == 409
    other = client.post(f"{URL}?type=CUSTOMER_CATEGORY", json={"name": "Night Slot", "type": "CUSTOMER_CATEGORY"}, headers=h).json()
    clash = client.put(f"{URL}/CUSTOMER_CATEGORY/{other['id']}", json={"name": "WEEKEND SLOT"}, headers=h)
    assert clash.status_code == 409

    # view + edit
    viewed = [i for i in _items(client.get(f"{URL}?type=CUSTOMER_CATEGORY", headers=h)) if i["id"] == cat["id"]]
    assert viewed and viewed[0]["name"] == "Weekend Slot"
    edited = client.put(f"{URL}/CUSTOMER_CATEGORY/{cat['id']}", json={"name": "Weekend Slots"}, headers=h)
    assert edited.status_code == 200 and edited.json()["name"] == "Weekend Slots"
    same = client.put(f"{URL}/CUSTOMER_CATEGORY/{cat['id']}", json={"name": "Weekend Slots", "description": "x"}, headers=h)
    assert same.status_code == 200  # renaming to itself is not a duplicate

    # a category used by a doctor cannot be deleted
    with TestingSessionLocal() as db:
        db.add(Doctor(code="CATTEST1", full_name="Dr Category Test", category=cat["code"]))
        db.commit()
    blocked = client.delete(f"{URL}/CUSTOMER_CATEGORY/{cat['id']}", headers=h)
    assert blocked.status_code == 409 and "in use" in blocked.json()["detail"]

    # an unused one deletes (soft) and disappears from the list
    gone = client.delete(f"{URL}/CUSTOMER_CATEGORY/{other['id']}", headers=h)
    assert gone.status_code == 200
    names = [i["name"] for i in _items(client.get(f"{URL}?type=CUSTOMER_CATEGORY", headers=h))]
    assert "Night Slot" not in names and "Weekend Slots" in names

    # tidy up the test doctor and category so other tests see the original data
    with TestingSessionLocal() as db:
        db.query(Doctor).filter(Doctor.code == "CATTEST1").delete()
        db.commit()
    assert client.delete(f"{URL}/CUSTOMER_CATEGORY/{cat['id']}", headers=h).status_code == 200


def test_only_admin_can_write(client: TestClient) -> None:
    admin = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    target = _items(client.get(f"{URL}?type=CUSTOMER_CATEGORY", headers=admin))[0]
    for role in ("manager", "mr"):
        h = {"Authorization": f"Bearer {get_token(client, role)}"}
        assert client.post(f"{URL}?type=CUSTOMER_CATEGORY", json={"name": "Hack", "type": "CUSTOMER_CATEGORY"}, headers=h).status_code == 403
        assert client.put(f"{URL}/CUSTOMER_CATEGORY/{target['id']}", json={"name": "Hack"}, headers=h).status_code == 403
        assert client.delete(f"{URL}/CUSTOMER_CATEGORY/{target['id']}", headers=h).status_code == 403
