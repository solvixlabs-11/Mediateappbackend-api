"""P1-10: bounded area search for pickers, and optional paging for /leaves, /tours and /approvals/my-requests.

Backward compatibility is part of the contract: without the new parameters every endpoint answers exactly as
before (older mobile builds keep working).
"""

from datetime import date, datetime, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.approvals.models import ApprovalRequest
from app.modules.leaves.models import LeaveRequest
from app.modules.masters.models import Area, City, State
from app.modules.tours.models import TourProgram
from app.modules.users.models import User

MR_EMAIL = "mr@mediatehealthcare.com"


def _user_id(db: Session, email: str) -> int:
    return db.query(User.id).filter(User.email == email).scalar()


# ----------------------------------------------------------------------------------------------------------------
# /masters/areas/search
# ----------------------------------------------------------------------------------------------------------------


def _make_geo(db: Session) -> tuple[State, City, City, list[Area]]:
    tag = uuid4().hex[:6].upper()
    state = State(name=f"P110 State {tag}", code=f"P{tag[:5]}")
    db.add(state)
    db.flush()
    city = City(state_id=state.id, name=f"P110 City {tag}")
    other_city = City(state_id=state.id, name=f"P110 Other {tag}")
    db.add_all([city, other_city])
    db.flush()
    names = [f"Zq{tag} Andheri", f"Zq{tag} Bandra", f"Zq{tag} Colaba", f"Zq{tag} 50%_Off"]
    areas = [Area(city_id=city.id, name=n, pincode=f"9{i}0011") for i, n in enumerate(names)]
    areas.append(Area(city_id=other_city.id, name=f"Zq{tag} Dadar", pincode="980011"))
    inactive = Area(city_id=city.id, name=f"Zq{tag} Closed", pincode="970011", is_active=False)
    areas.append(inactive)
    db.add_all(areas)
    db.commit()
    return state, city, other_city, areas


def _drop_geo(db: Session, state: State, cities: list[City], areas: list[Area]) -> None:
    for a in areas:
        db.delete(a)
    for c in cities:
        db.delete(c)
    db.delete(state)
    db.commit()


def test_area_search_is_bounded_matches_and_carries_location(
    client: TestClient, db_session: Session, mr_headers: dict[str, str]
) -> None:
    state, city, other, areas = _make_geo(db_session)
    tag = areas[0].name.split(" ")[0]  # "Zq<TAG>"
    try:
        res = client.get("/api/v1/masters/areas/search", params={"q": tag.lower()}, headers=mr_headers)
        assert res.status_code == 200, res.text
        rows = res.json()
        names = [r["name"] for r in rows]
        # active only, ordered by name, case-insensitive match; the inactive area is never offered
        assert names == sorted(names)
        assert f"{tag} Closed" not in names
        assert len(names) == 5
        andheri = next(r for r in rows if r["name"].endswith("Andheri"))
        assert andheri["city_name"] == city.name
        assert andheri["state_name"] == state.name
        assert andheri["state_id"] == state.id
        assert andheri["pincode"] == "900011"

        # city filter
        res = client.get("/api/v1/masters/areas/search", params={"q": tag, "city_id": other.id}, headers=mr_headers)
        assert [r["name"] for r in res.json()] == [f"{tag} Dadar"]

        # city name (the mobile picker always matched it)
        res = client.get(
            "/api/v1/masters/areas/search", params={"q": other.name.lower(), "limit": 50}, headers=mr_headers
        )
        assert [r["name"] for r in res.json()] == [f"{tag} Dadar"]

        # PIN code prefix
        res = client.get("/api/v1/masters/areas/search", params={"q": "910"}, headers=mr_headers)
        assert f"{tag} Bandra" in [r["name"] for r in res.json()]

        # the user's % and _ are literal characters, not wildcards
        res = client.get("/api/v1/masters/areas/search", params={"q": f"{tag} 50%_"}, headers=mr_headers)
        assert [r["name"] for r in res.json()] == [f"{tag} 50%_Off"]
        res = client.get("/api/v1/masters/areas/search", params={"q": f"{tag} %"}, headers=mr_headers)
        assert [r["name"] for r in res.json()] == []

        # pages: bounded, no overlap, together the same as one big page
        page1 = client.get("/api/v1/masters/areas/search", params={"q": tag, "limit": 2}, headers=mr_headers).json()
        page2 = client.get(
            "/api/v1/masters/areas/search", params={"q": tag, "limit": 2, "offset": 2}, headers=mr_headers
        ).json()
        assert len(page1) == 2 and len(page2) == 2
        assert [r["id"] for r in page1 + page2] == [r["id"] for r in rows[:4]]
    finally:
        _drop_geo(db_session, state, [city, other], areas)


def test_area_search_limits_and_auth(client: TestClient, mr_headers: dict[str, str]) -> None:
    assert client.get("/api/v1/masters/areas/search").status_code == 401
    assert client.get("/api/v1/masters/areas/search", params={"limit": 51}, headers=mr_headers).status_code == 422
    assert client.get("/api/v1/masters/areas/search", params={"limit": 0}, headers=mr_headers).status_code == 422
    res = client.get("/api/v1/masters/areas/search", headers=mr_headers)  # no text: first page by name
    assert res.status_code == 200
    assert len(res.json()) <= 20


def test_full_area_list_is_unchanged(client: TestClient, db_session: Session, mr_headers: dict[str, str]) -> None:
    """Older app versions still get every area, in the same shape and order."""
    state, city, other, areas = _make_geo(db_session)
    try:
        res = client.get("/api/v1/masters/areas", headers=mr_headers)
        assert res.status_code == 200
        body = res.json()
        expected = (
            db_session.query(Area)
            .filter(Area.is_deleted == False, Area.is_active == True)  # noqa: E712
            .order_by(Area.name.asc())
            .all()
        )
        assert [a["id"] for a in body] == [a.id for a in expected]
        assert set(body[0].keys()) == {"id", "city_id", "name", "pincode", "is_active"}
    finally:
        _drop_geo(db_session, state, [city, other], areas)


# ----------------------------------------------------------------------------------------------------------------
# /leaves, /tours, /approvals/my-requests: optional paging
# ----------------------------------------------------------------------------------------------------------------


def _seed_lists(db: Session, user_id: int, marker: str, n: int = 7) -> list[object]:
    """n leaves, tours and requests for the user; several share the same date to exercise the tie-breaker."""
    base = date(2031, 1, 1)
    rows: list[object] = []
    for i in range(n):
        day = base + timedelta(days=i // 3)  # groups of 3 rows with the same date
        rows.append(
            LeaveRequest(user_id=user_id, leave_type="CASUAL", start_date=day, end_date=day, reason=marker)
        )
        rows.append(TourProgram(user_id=user_id, title=marker, start_date=day, end_date=day))
        rows.append(
            ApprovalRequest(
                entity_type="LEAVE",
                entity_id=900000 + i,
                requester_id=user_id,
                title=marker,
                created_at=datetime(2031, 1, 1) + timedelta(hours=i // 3),
            )
        )
    db.add_all(rows)
    db.commit()
    return rows


def _pages(client: TestClient, url: str, headers: dict[str, str], size: int) -> list[dict]:
    out: list[dict] = []
    offset = 0
    while True:
        res = client.get(url, params={"limit": size, "offset": offset}, headers=headers)
        assert res.status_code == 200, res.text
        page = res.json()
        assert len(page) <= size
        out.extend(page)
        if len(page) < size:
            return out
        offset += size


def test_lists_page_without_gaps_or_repeats_and_full_list_unchanged(
    client: TestClient, db_session: Session, mr_headers: dict[str, str]
) -> None:
    marker = f"P110-{uuid4().hex[:8]}"
    rows = _seed_lists(db_session, _user_id(db_session, MR_EMAIL), marker)
    try:
        for url, sort_key in (
            ("/api/v1/leaves", "start_date"),
            ("/api/v1/tours", "start_date"),
            ("/api/v1/approvals/my-requests", "created_at"),
        ):
            full = client.get(url, headers=mr_headers)
            assert full.status_code == 200, (url, full.text)
            full_rows = full.json()
            paged = _pages(client, url, mr_headers, size=2)
            # same rows, each exactly once
            assert sorted(r["id"] for r in paged) == sorted(r["id"] for r in full_rows), url
            assert len({r["id"] for r in paged}) == len(paged), url
            # newest first, ties broken by id (newest id first)
            keys = [(r[sort_key], r["id"]) for r in paged]
            assert keys == sorted(keys, reverse=True), url
            # the full list (no parameters) keeps its old order: newest first
            assert [r[sort_key] for r in full_rows] == sorted((r[sort_key] for r in full_rows), reverse=True), url
    finally:
        for r in rows:
            db_session.delete(r)
        db_session.commit()


def test_paging_keeps_role_scoping_and_bounds(
    client: TestClient, db_session: Session, mr_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    admin_id = _user_id(db_session, "admin@mediatehealthcare.com")
    marker = f"P110-{uuid4().hex[:8]}"
    rows = _seed_lists(db_session, admin_id, marker, n=3)  # rows of ANOTHER user
    try:
        mr_id = _user_id(db_session, MR_EMAIL)
        for url, owner in (("/api/v1/leaves", "user_id"), ("/api/v1/tours", "user_id")):
            page = client.get(url, params={"limit": 200}, headers=mr_headers).json()
            assert all(r[owner] == mr_id for r in page), url
        mine = client.get("/api/v1/approvals/my-requests", params={"limit": 200}, headers=mr_headers).json()
        assert marker not in [r["title"] for r in mine]

        for url in ("/api/v1/leaves", "/api/v1/tours", "/api/v1/approvals/my-requests"):
            assert client.get(url, params={"limit": 201}, headers=mr_headers).status_code == 422, url
            assert client.get(url, params={"limit": 0}, headers=mr_headers).status_code == 422, url
            assert client.get(url, params={"offset": -1}, headers=mr_headers).status_code == 422, url
    finally:
        for r in rows:
            db_session.delete(r)
        db_session.commit()
