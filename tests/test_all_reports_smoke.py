"""Smoke test: every AVAILABLE report in the live catalog must run for an Admin with HTTP 200.

Catches latent runtime bugs in rarely used report definitions (e.g. reading attributes that do not exist on the
ORM model). The catalog is the source of truth: reports registered only in the legacy registry are not
reachable and are deliberately not exercised here.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.reports.models import ReportDefinition
from app.modules.users.models import User


def _available_keys(client: TestClient, headers: dict[str, str]) -> list[str]:
    keys: list[str] = []
    page = 1
    while True:
        res = client.get("/api/v1/reports", params={"page": page, "page_size": 100}, headers=headers)
        assert res.status_code == 200, res.text
        body = res.json()
        items = body.get("items") or body.get("reports") or []
        keys += [i["key"] for i in items if i.get("status", "AVAILABLE") == "AVAILABLE"]
        if len(items) < 100:
            return keys
        page += 1


def test_every_available_catalog_report_runs_for_admin(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    # The catalog is table-driven (report_definitions) and not part of the baseline test seed.
    from seed import seed_report_definitions

    seed_report_definitions.run(db_session)
    db_session.commit()
    try:
        mr_id = db_session.query(User).filter(User.email == "mr@mediatehealthcare.com").one().id
        failures = _run_all(client, admin_headers, mr_id)
    finally:
        db_session.query(ReportDefinition).delete()
        db_session.commit()
    assert not failures, "\n".join(failures)


_SAMPLE_VALUES: dict[str, object] = {
    "date_range": {"from": "2026-11-01", "to": "2026-11-30"},
    "date": "2026-11-15",
    "month": 11,
    "year": 2026,
    "financial_year": "2026-2027",
    "start_time": "09:00",
    "end_time": "18:00",
}


def _filters_for(client: TestClient, headers: dict[str, str], key: str, mr_id: int) -> dict[str, object]:
    """Build a valid filter set from the report's own filter schema (required fields only)."""
    definition = client.get(f"/api/v1/reports/{key}", headers=headers).json()
    filters: dict[str, object] = {}
    for field in definition.get("filter_schema", {}).get("fields", []):
        if not (field.get("required") or field.get("at_least_one")):
            continue
        ftype = field["type"]
        if ftype == "multi_select":
            filters[field["name"]] = [mr_id]
        elif ftype == "select":
            filters[field["name"]] = mr_id
        elif ftype in _SAMPLE_VALUES:
            filters[field["name"]] = _SAMPLE_VALUES[ftype]
    return filters


def _run_all(client: TestClient, admin_headers: dict[str, str], mr_id: int) -> list[str]:
    keys = _available_keys(client, admin_headers)
    assert keys, "catalog returned no AVAILABLE reports"
    failures = []
    for key in keys:
        try:
            res = client.post(
                f"/api/v1/reports/{key}/run",
                json={
                    "filters": _filters_for(client, admin_headers, key, mr_id),
                    "page": 1,
                    "page_size": 20,
                },
                headers=admin_headers,
            )
        except Exception as exc:  # TestClient re-raises unhandled server errors
            failures.append(f"{key}: unhandled {type(exc).__name__}: {str(exc)[:160]}")
            continue
        # A report with mandatory filters legitimately answers 400 REPORT_FILTER_REQUIRED to an empty filter set.
        if res.status_code == 400 and res.json().get("code") == "REPORT_FILTER_REQUIRED":
            continue
        if res.status_code != 200:
            failures.append(f"{key}: HTTP {res.status_code} {res.text[:160]}")
    return failures
