"""Health endpoints router."""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.modules.health.schemas import HealthResponse, ReadyResponse
from app.modules.health.service import HealthService

router = APIRouter(tags=["Health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Service Health Check",
    description="Returns basic liveness status and version of the API.",
)
def get_health() -> HealthResponse:
    """Return basic health status."""
    return HealthService.get_health()


@router.get(
    "/ready",
    response_model=ReadyResponse,
    summary="Service Readiness Check",
    description="Returns detailed readiness checks for external services like SQL Server.",
)
def get_ready(response: Response, db: Session = Depends(get_db)) -> ReadyResponse:
    """Return dependency readiness status: HTTP 503 (same body) while the database cannot be reached."""
    ready = HealthService.get_readiness(db=db)
    if ready.status != "ready":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ready
