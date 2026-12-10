"""Tests for Masters and Geography module."""

from fastapi.testclient import TestClient

from tests.auth_helpers import sign_in


def get_token(client: TestClient, role: str = "admin") -> str:
    """Helper to authenticate and get JWT access token."""
    creds = {
        "admin": ("admin@mediatehealthcare.com", "Admin@123"),
        "mr": ("mr@mediatehealthcare.com", "Mr@123"),
        "manager": ("manager@mediatehealthcare.com", "Manager@123"),
    }
    email, password = creds.get(role, ("admin@mediatehealthcare.com", "Admin@123"))
    response = sign_in(client, email, password)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def test_get_master_items_by_type(client: TestClient) -> None:
    """Verify master items endpoint filtered by type."""
    token = get_token(client, "admin")
    response = client.get(
        "/api/v1/masters?type=SPECIALIZATION",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    items = response.json()
    assert len(items) > 0
    assert any(item["name"] == "ORTHO" for item in items)


def test_bulk_dropdowns(client: TestClient) -> None:
    """Verify bulk dropdowns returns key-value options for all categories."""
    token = get_token(client, "mr")
    response = client.get(
        "/api/v1/masters/bulk-dropdowns",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    data = response.json()
    assert "specializations" in data
    assert len(data["specializations"]) > 0
    spec = data["specializations"][0]
    assert "code" in spec
    assert "name" in spec
    assert "id" in spec
    assert "states" in data


def test_geography_hierarchy(client: TestClient) -> None:
    """Verify state -> city -> area hierarchy."""
    token = get_token(client, "mr")
    # 1. Get States
    states_resp = client.get(
        "/api/v1/masters/states",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert states_resp.status_code == 200
    states = states_resp.json()
    assert len(states) > 0
    mh = next((s for s in states if s["code"] == "MH"), states[0])

    # 2. Get Cities for State
    cities_resp = client.get(
        f"/api/v1/masters/cities?state_id={mh['id']}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert cities_resp.status_code == 200
    cities = cities_resp.json()
    assert len(cities) > 0

    # 3. Get Areas for City
    city_id = cities[0]["id"]
    areas_resp = client.get(
        f"/api/v1/masters/areas?city_id={city_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert areas_resp.status_code == 200
    areas = areas_resp.json()
    assert isinstance(areas, list)


def test_create_master_item_admin(client: TestClient) -> None:
    """Verify admin can create a custom master item."""
    token = get_token(client, "admin")
    response = client.post(
        "/api/v1/masters",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "type": "SPECIALIZATION",
            "code": "RHEUMATOLOGY_CUSTOM",
            "name": "Rheumatology Custom",
            "display_order": 99,
        },
    )
    assert response.status_code == 201
    data = response.json()
    assert data["code"] == "RHEUMATOLOGY_CUSTOM"
    assert data["name"] == "Rheumatology Custom"


def test_create_master_item_mr_forbidden(client: TestClient) -> None:
    """Verify MR role cannot create a master item."""
    token = get_token(client, "mr")
    response = client.post(
        "/api/v1/masters",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "type": "SPECIALIZATION",
            "code": "TEST_SPEC",
            "name": "Test Spec",
        },
    )
    assert response.status_code == 403


EXPECTED_DESIGNATIONS = [
    ("ADMIN", "System Administrator"),
    ("ARBH", "Assi. Regional Business Head"),
    ("BH", "Business Head"),
    ("DBH", "DIVISIONAL BUSINESS HEAD"),
    ("DIRECTOR", "Director"),
    ("MD", "Managing Director"),
    ("MR", "Medical Representative"),
    ("RBH", "Regional Business Head"),
    ("ZBM", "Zonal Business Manager"),
]


def test_designations_are_exactly_the_nine(client: TestClient) -> None:
    """Designation grid returns exactly the 9 designations, in order, from the database."""
    token = get_token(client, "admin")
    response = client.get(
        "/api/v1/masters/designations",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 9
    assert (body["showing_from"], body["showing_to"], body["pages"]) == (1, 9, 1)
    assert [r["sr_no"] for r in body["items"]] == list(range(1, 10))
    assert [(r["name"], r["description"]) for r in body["items"]] == EXPECTED_DESIGNATIONS


def test_designations_search_filter_and_paging(client: TestClient) -> None:
    """Search, per-field filter and pagination work on the designation grid."""
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    r = client.get("/api/v1/masters/designations?search=business", headers=h).json()
    assert [i["name"] for i in r["items"]] == ["ARBH", "BH", "DBH", "RBH", "ZBM"]
    r = client.get("/api/v1/masters/designations?search=bh&search_by=name", headers=h).json()
    assert [i["name"] for i in r["items"]] == ["ARBH", "BH", "DBH", "RBH"]
    r = client.get("/api/v1/masters/designations?page=2&page_size=4", headers=h).json()
    assert (r["showing_from"], r["showing_to"], r["pages"]) == (5, 8, 3)
    assert r["items"][0]["sr_no"] == 5
    bad = client.get("/api/v1/masters/designations?search=x&search_by=id", headers=h)
    assert bad.status_code == 422


def test_designation_crud_via_masters(client: TestClient) -> None:
    """Admin can add, edit and delete a designation; the grid reflects it."""
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    created = client.post(
        "/api/v1/masters?type=DESIGNATION", json={"name": "TEMPDES", "description": "Temp"}, headers=h
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["id"]
    assert client.get("/api/v1/masters/designations", headers=h).json()["total"] == 10
    assert client.put(
        f"/api/v1/masters/DESIGNATION/{item_id}", json={"description": "Edited"}, headers=h
    ).json()["description"] == "Edited"
    assert client.delete(f"/api/v1/masters/DESIGNATION/{item_id}", headers=h).status_code == 200
    assert client.get("/api/v1/masters/designations", headers=h).json()["total"] == 9


def test_designations_readable_by_mr(client: TestClient) -> None:
    """Any signed-in user can read the list; MR cannot write."""
    h = {"Authorization": f"Bearer {get_token(client, 'mr')}"}
    assert client.get("/api/v1/masters/designations", headers=h).status_code == 200
    assert client.post(
        "/api/v1/masters?type=DESIGNATION", json={"name": "NOPE"}, headers=h
    ).status_code == 403


def test_masters_live_in_separate_tables(client: TestClient) -> None:
    """Designation, qualification and specialization each have their own table."""
    from app.db.session import SessionLocal
    from app.modules.masters.models import Designation, MasterItem, Qualification, Specialization

    with SessionLocal() as db:
        assert db.query(Designation).filter(Designation.is_deleted == False).count() == 9  # noqa: E712
        assert db.query(Qualification).count() > 0
        assert db.query(Specialization).count() > 0
        stray = (
            db.query(MasterItem)
            .filter(MasterItem.type.in_(["DESIGNATION", "QUALIFICATION", "SPECIALIZATION"]))
            .count()
        )
        assert stray == 0


def test_qualification_and_specialization_grids(client: TestClient) -> None:
    """Each dedicated master has the same searchable paginated list, plus type-aware edit/delete."""
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    for path, term in (("qualifications", "MBBS"), ("specializations", "ortho")):
        body = client.get(f"/api/v1/masters/{path}?search={term}", headers=h).json()
        assert body["total"] >= 1 and body["items"][0]["sr_no"] == 1
    created = client.post(
        "/api/v1/masters?type=QUALIFICATION", json={"name": "TESTQ", "description": "x"}, headers=h
    )
    assert created.status_code == 201, created.text
    qid = created.json()["id"]
    assert client.put(
        f"/api/v1/masters/QUALIFICATION/{qid}", json={"name": "TESTQ2"}, headers=h
    ).json()["name"] == "TESTQ2"
    assert client.delete(f"/api/v1/masters/QUALIFICATION/{qid}", headers=h).status_code == 200
    assert client.delete(f"/api/v1/masters/QUALIFICATION/{qid}", headers=h).status_code == 404
    quals = client.get("/api/v1/masters?type=QUALIFICATION", headers=h).json()
    assert all(q["type"] == "QUALIFICATION" for q in quals)


def test_speciality_and_qualification_masters_match_provided_lists(client: TestClient) -> None:
    """Speciality (89) and Qualification (135) masters hold the supplied lists (one duplicate O&G and one MS removed); Sr. + Name only."""
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    # an earlier test adds one custom specialization; remove it so only the seeded list remains
    for extra in client.get("/api/v1/masters/specializations?search=Rheumatology", headers=h).json()["items"]:
        client.delete(f"/api/v1/masters/SPECIALIZATION/{extra['id']}", headers=h)
    spec = client.get("/api/v1/masters/specializations", headers=h).json()
    assert spec["total"] == 89 and spec["pages"] == 9
    assert spec["columns"] == ["sr_no", "name"]
    assert [i["name"] for i in spec["items"]][:3] == ["B-PHARM", "BAMS", "BDS"]
    assert spec["items"][-1]["name"] == "ENT" and spec["items"][-1]["sr_no"] == 10
    page9 = client.get("/api/v1/masters/specializations?page=9", headers=h).json()
    assert page9["items"][-1]["name"] == "UROLOGIST" and page9["showing_to"] == 89
    qual = client.get("/api/v1/masters/qualifications?page_size=100", headers=h).json()
    assert qual["total"] == 135 and qual["columns"] == ["sr_no", "name"]
    assert [i["name"] for i in qual["items"]][:3] == [",DGO", ",MBBS MS", ",MBBS,DGO"]
    assert all(i["description"] is None for i in qual["items"])
    last = client.get("/api/v1/masters/qualifications?page=2&page_size=100", headers=h).json()
    assert last["items"][-1]["name"] == "SUR" and last["showing_to"] == 135
    des = client.get("/api/v1/masters/designations", headers=h).json()
    assert des["columns"] == ["sr_no", "name", "description"]


def test_name_only_create_gets_unique_code(client: TestClient) -> None:
    """Adding with just a Name works, even when the derived code already exists (e.g. DGO)."""
    h = {"Authorization": f"Bearer {get_token(client, 'admin')}"}
    r = client.post("/api/v1/masters?type=QUALIFICATION", json={"name": "DGO"}, headers=h)
    assert r.status_code == 201, r.text
    assert r.json()["code"] != "DGO" and r.json()["name"] == "DGO"
    again = client.post("/api/v1/masters?type=QUALIFICATION", json={"name": "DGO"}, headers=h)
    assert again.status_code == 201 and again.json()["code"] != r.json()["code"]
    explicit = client.post(
        "/api/v1/masters?type=QUALIFICATION", json={"name": "X", "code": "DGO"}, headers=h
    )
    assert explicit.status_code == 409
