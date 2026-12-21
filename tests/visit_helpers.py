"""Shared test helper: a visit needs the employee's punch-in for the day (no automatic check-in since 2026-12-22)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

# Same spot as the customers the tests create, so the punch-in passes the GPS checks
PUNCH_SPOT = {"latitude": 21.1702, "longitude": 72.8311, "accuracy": 10.0}  # = SPOT in test_customer_scope


def punch_in(client: TestClient, headers: dict[str, str], **spot: float):
    """Punch in for today (IST). A second call the same day returns 409 and changes nothing."""
    return client.post("/api/v1/attendance/check-in", headers=headers,
                       json={**PUNCH_SPOT, **spot, "client_uuid": uuid.uuid4().hex})
