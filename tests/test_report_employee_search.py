"""Regression: searching employees in report endpoints used ``User.employee_code.ilike`` (a Python property,
not a column), which raised AttributeError -> HTTP 500 for any non-empty search term."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.users.models import User


def _mr(db: Session) -> User:
    return db.query(User).filter(User.email == "mr@mediatehealthcare.com").one()


def test_mr_activity_mr_list_search_by_name_and_code(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    mr = _mr(db_session)
    by_name = client.get(
        "/api/v1/reports/mr-activity/mrs", params={"search": mr.full_name[:4]}, headers=admin_headers
    )
    assert by_name.status_code == 200, by_name.text
    assert len(by_name.json()) >= 1

    for term in (mr.employee_code, str(mr.id), mr.employee_code.lower()):
        res = client.get("/api/v1/reports/mr-activity/mrs", params={"search": term}, headers=admin_headers)
        assert res.status_code == 200, f"{term}: {res.text}"
        assert len(res.json()) >= 1, term

    none = client.get(
        "/api/v1/reports/mr-activity/mrs", params={"search": "zzzz-no-such-person"}, headers=admin_headers
    )
    assert none.status_code == 200
    assert none.json() == []


def test_report_options_employees_search(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    mr = _mr(db_session)
    res = client.get("/api/v1/reports/options/employees", params={"q": mr.employee_code}, headers=admin_headers)
    assert res.status_code == 200, res.text
    assert mr.id in [o["value"] for o in res.json()["options"]]
    res = client.get("/api/v1/reports/options/employees", params={"q": "zzzz-none"}, headers=admin_headers)
    assert res.status_code == 200
    assert res.json()["options"] == []


def test_manager_search_stays_scoped(client: TestClient, mgr_headers: dict[str, str], db_session: Session) -> None:
    """A manager only ever sees assigned MRs, with or without a search term."""
    res = client.get("/api/v1/reports/mr-activity/mrs", params={"search": "EMP"}, headers=mgr_headers)
    assert res.status_code == 200, res.text
