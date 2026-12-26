"""Regression tests: reports must run and serialize through the schema-driven endpoint."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.users.models import Role, User
from seed import seed_report_definitions


@pytest.fixture(autouse=True)
def _seed_report_catalog(db_session: Session) -> None:
    """The shared test DB is not seeded with report definitions by default."""
    seed_report_definitions.run(db_session)
    db_session.commit()


def test_not_login_web_report_serializes_roles(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    # Its own person who never logged in: other tests may have signed in everybody else
    role_id = db_session.query(Role.id).filter(Role.code == "MR").scalar()
    email = f"never-{uuid.uuid4().hex[:8]}@test.local"
    person = User(email=email, full_name="0 Never Logged In", role_id=role_id, hashed_password="x", is_active=True)
    db_session.add(person)
    db_session.commit()
    res = client.post(
        "/api/v1/reports/not_login_web/run",
        headers=admin_headers,
        json={"filters": {"date_range": {"from": "2026-11-01", "to": "2026-11-30"}}, "page": 1, "page_size": 5},
    )
    assert res.status_code == 200, res.text
    rows = res.json()["rows"]
    person.is_active = False  # leave no extra active person for other tests
    db_session.commit()
    assert rows and all(isinstance(r["role"], str) for r in rows)
    assert ("0 Never Logged In", "MR", "Never") in [(r["employee"], r["role"], r["last_login"]) for r in rows]


def test_get_report_returns_definition_not_rows(client: TestClient, admin_headers: dict[str, str]) -> None:
    """Clients must use POST /run for data: GET /{key} is the definition (mobile used to rely on rows here)."""
    res = client.get("/api/v1/reports/visit_analysis", headers=admin_headers)
    assert res.status_code == 200
    body = res.json()
    assert "filter_schema" in body and "rows" not in body and "items" not in body
