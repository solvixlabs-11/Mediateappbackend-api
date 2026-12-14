"""Old Tour Programs (``tour_programs``) for tests.

MR and Manager can no longer create these through ``POST /api/v1/tours`` (retired in favour of the Monthly Tour
Plan v2). Existing rows in real databases still have to be read and decided, so tests create them the way they
already exist: through ``TourService`` directly, as the given user. The service's own rules (lock, overlap) still
apply, and failures come back as a status code like the API would return.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.modules.tours.schemas import TourProgramCreateRequest
from app.modules.tours.service import TourService
from app.modules.users.models import User
from tests.conftest import TestingSessionLocal


@dataclass
class LegacyTourResult:
    status_code: int
    body: dict[str, Any] = field(default_factory=dict)

    def json(self) -> dict[str, Any]:
        return self.body

    @property
    def text(self) -> str:
        return str(self.body)


def legacy_tour(client: TestClient, headers: dict[str, str], payload: dict[str, Any]) -> LegacyTourResult:
    """Create an old Tour Program owned by the user of ``headers``, as pre-existing data."""
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    with TestingSessionLocal() as db:
        user = db.get(User, int(me.json()["id"]))
        try:
            created = TourService(db).create_tour(TourProgramCreateRequest(**payload), user)
        except HTTPException as err:
            db.rollback()
            return LegacyTourResult(err.status_code, {"detail": err.detail})
        db.commit()
        return LegacyTourResult(201, created.model_dump(mode="json"))
