"""Pytest suite for Reports Catalog v3 endpoints, scoping, validation, and exports."""

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.auth_helpers import sign_in


@pytest.fixture
def client():
    return TestClient(app)


def test_reports_catalog_v3(client):
    from seed.base import load_json

    """Catalog endpoint returns every seeded active report with groups and pagination."""
    # This test talks to the app's own throw-away DB; load the catalog it asserts on
    from app.db.session import SessionLocal
    from seed import seed_report_definitions

    with SessionLocal() as seed_session:
        seed_report_definitions.run(seed_session)
        seed_session.commit()

    # Login as admin to get token
    login_res = sign_in(client, "admin@mediatehealthcare.com")
    assert login_res.status_code == 200, login_res.text

    token = login_res.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Catalog
    res = client.get("/api/v1/reports", headers=headers)
    assert res.status_code == 200
    data = res.json()
    # stored catalog rows plus reports declared in code (meeting_report, area_wise_visits)
    assert data["total"] == len(load_json("report_definitions.json")) + 2

    assert len(data["groups"]) > 0

    # 2. Options
    res_opts = client.get("/api/v1/reports/options/states", headers=headers)
    assert res_opts.status_code == 200
    assert len(res_opts.json()["options"]) > 0

    # 3. Run
    run_payload = {
        "filters": {"month": "11", "year": 2026, "status": "ALL"},
        "page": 1,
        "page_size": 20,
    }
    res_run = client.post("/api/v1/reports/daily_call_report/run", json=run_payload, headers=headers)
    assert res_run.status_code == 200
    run_data = res_run.json()
    assert "columns" in run_data
    assert "summary" in run_data
    assert "rows" in run_data

    # 4. Coming soon report
    res_cs = client.post("/api/v1/reports/track_report/run", json=run_payload, headers=headers)
    assert res_cs.status_code == 400
    assert res_cs.headers.get("x-error-code") == "REPORT_NOT_AVAILABLE"

    # 5. Export XLSX
    res_exp = client.post("/api/v1/reports/daily_call_report/export?format=xlsx", json={"filters": run_payload["filters"]}, headers=headers)
    assert res_exp.status_code == 200
    assert len(res_exp.content) > 0

    # 6. Export PDF
    res_pdf = client.post("/api/v1/reports/daily_call_report/export?format=pdf", json={"filters": run_payload["filters"]}, headers=headers)
    assert res_pdf.status_code == 200
    assert res_pdf.content.startswith(b"%PDF")
