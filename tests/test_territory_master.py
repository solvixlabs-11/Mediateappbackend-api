"""Territory Master: own table, exact seed data, searchable/paginated API, CRUD."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_masters import get_token

SEED = json.loads(
    (Path(__file__).resolve().parents[1] / "seed" / "data" / "territory_master.json").read_text(
        encoding="utf-8"
    )
)
URL = "/api/v1/masters/territory-master"


def _h(client: TestClient, role: str = "admin") -> dict[str, str]:
    return {"Authorization": f"Bearer {get_token(client, role)}"}


def _all(client: TestClient, h: dict[str, str]) -> list[dict]:
    rows: list[dict] = []
    page = 1
    while True:
        body = client.get(f"{URL}?page={page}&page_size=500", headers=h).json()
        rows += body["items"]
        if page >= body["pages"]:
            return rows
        page += 1


def test_seed_file_is_complete() -> None:
    """178 records: codes 1-177 and IND01, none duplicated; exact spacing kept."""
    codes = [r["code"] for r in SEED]
    assert len(SEED) == 178 and len(set(codes)) == 178
    assert set(codes) == {str(i) for i in range(1, 178)} | {"IND01"}
    by = {r["code"]: r for r in SEED}
    assert by["90"]["name"] == " GOA" and by["96"]["name"] == "DURG " and by["102"]["name"] == "BERHAMPUR "
    assert by["116"]["remarks"] == "BHUBANESWAR" and by["35"]["name"] == "ROURKELA, ROURKELA"
    assert by["106"]["is_pool"] is True and by["1"]["is_pool"] is False
    assert sum(r["is_pool"] for r in SEED) == 23 and sum(1 for r in SEED if r["remarks"]) == 5


def test_database_matches_seed_exactly(client: TestClient) -> None:
    rows = _all(client, _h(client))
    assert len(rows) == 178
    assert [(r["code"], r["name"], r["remarks"], r["is_pool"], r["ref_unique_code"]) for r in rows] == [
        (s["code"], s["name"], s["remarks"], s["is_pool"], s["ref_unique_code"]) for s in SEED
    ]
    assert [r["sr_no"] for r in rows] == list(range(1, 179))


def test_grid_search_filter_paging(client: TestClient) -> None:
    h = _h(client)
    body = client.get(URL, headers=h).json()
    assert body["total"] == 178 and body["pages"] == 18 and body["showing_to"] == 10
    assert body["columns"] == ["sr_no", "code", "name", "remarks", "is_pool", "ref_unique_code"]
    pool = client.get(f"{URL}?is_pool=true&page_size=500", headers=h).json()
    assert pool["total"] == 23 and all(i["is_pool"] for i in pool["items"])
    code = client.get(f"{URL}?search=IND01&search_by=code", headers=h).json()
    assert [i["name"] for i in code["items"]] == ["PAN INDIA"]
    rem = client.get(f"{URL}?search=allahabad&search_by=remarks", headers=h).json()
    assert [i["code"] for i in rem["items"]] == ["31"]
    assert client.get(f"{URL}?search=x&search_by=bogus", headers=h).status_code == 422


def test_crud_and_permissions(client: TestClient) -> None:
    h = _h(client)
    created = client.post(
        URL, json={"code": "178", "name": "TEST TERR", "remarks": "r", "is_pool": True}, headers=h
    )
    assert created.status_code == 201, created.text
    rid = created.json()["id"]
    assert client.post(URL, json={"code": "178", "name": "DUP"}, headers=h).status_code == 409
    upd = client.put(f"{URL}/{rid}", json={"name": "TEST TERR 2", "is_pool": False, "ref_unique_code": "R1"}, headers=h)
    assert upd.json()["name"] == "TEST TERR 2" and upd.json()["is_pool"] is False
    assert upd.json()["ref_unique_code"] == "R1"
    assert client.get(f"{URL}/{rid}", headers=h).status_code == 200
    assert client.delete(f"{URL}/{rid}", headers=h).status_code == 200
    assert client.get(f"{URL}/{rid}", headers=h).status_code == 404
    mr = _h(client, "mr")
    assert client.get(URL, headers=mr).status_code == 200
    assert client.post(URL, json={"code": "999", "name": "X"}, headers=mr).status_code == 403
    assert client.delete(f"{URL}/1", headers=mr).status_code == 403
