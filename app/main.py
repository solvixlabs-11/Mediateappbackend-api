"""FastAPI application entrypoint."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from scalar_fastapi import get_scalar_api_reference

from app.core.config import get_settings
from app.core.errors import register_error_handlers
from app.core.http_security import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.logging import get_logger, setup_logging
from app.core.rbac import enforce_role_policy
from app.core.request_id import RequestIdMiddleware
from app.modules.approvals.reviews import router as reviews_router
from app.modules.approvals.router import router as approvals_router
from app.modules.attendance.router import router as attendance_router
from app.modules.audit.hooks import register_audit_hooks
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.company_profile.router import router as company_profile_router
from app.modules.customers.assignments_router import router as customer_assignments_router
from app.modules.customers.router import router as customers_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.dcr.admin_visits_router import router as admin_visits_router
from app.modules.dcr.router import router as dcr_router
from app.modules.deviations.router import router as deviations_router
from app.modules.employee_areas.router import router as employee_areas_router
from app.modules.files.router import router as files_router
from app.modules.health.router import router as health_router
from app.modules.hierarchy.router import router as hierarchy_router
from app.modules.holidays.router import router as holidays_router
from app.modules.leaves.router import router as leaves_router
from app.modules.mappings.router import router as mappings_router
from app.modules.masters.router import router as masters_router
from app.modules.masters.territory_master import router as territory_master_router
from app.modules.meetings.router import router as meetings_router
from app.modules.navigation.router import router as navigation_router
from app.modules.notifications.realtime import hub as realtime_hub
from app.modules.notifications.realtime import register_realtime_hooks
from app.modules.notifications.router import router as notifications_router
from app.modules.notifications.ws import router as notifications_ws_router
from app.modules.releases.router import router as releases_router
from app.modules.releases.version_router import router as app_version_router
from app.modules.reports.router import router as reports_router
from app.modules.security.router import router as security_router
from app.modules.settings.router import router as settings_router
from app.modules.tasks.router import router as tasks_router
from app.modules.territories.router import router as territories_router
from app.modules.tourplan.router import router as tourplan_router
from app.modules.tours.router import router as tours_router
from app.modules.users.router import router as users_router
from app.modules.workflow.router import router as workflow_router

register_audit_hooks()  # before/after audit trail for edits/deletes of key master records
register_realtime_hooks()  # live notification updates after a commit
setup_logging()
logger = get_logger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown events."""
    logger.info(
        "Starting %s v%s in %s mode",
        settings.PROJECT_NAME,
        settings.VERSION,
        settings.ENVIRONMENT,
    )
    from app.modules.attendance.scheduler import start_scheduler
    from app.modules.notifications.worker import start_push_worker

    scheduler = start_scheduler()
    stop_push_worker = start_push_worker()
    realtime_hub.start()
    yield
    await realtime_hub.stop()
    if stop_push_worker is not None:
        stop_push_worker()
    if scheduler is not None:
        scheduler.shutdown(wait=False)
    logger.info("Shutting down %s", settings.PROJECT_NAME)


_docs = settings.docs_enabled
app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_PREFIX}/openapi.json" if _docs else None,
    docs_url=f"{settings.API_V1_PREFIX}/docs" if _docs else None,
    redoc_url=f"{settings.API_V1_PREFIX}/redoc" if _docs else None,
    lifespan=lifespan,
)

# Middlewares (the last one added is the outermost)
app.add_middleware(RequestIdMiddleware)
_wildcard_cors = "*" in settings.ALLOWED_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=not _wildcard_cors,  # credentials are never combined with a wildcard origin
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-Request-ID", "Idempotency-Key"],
    expose_headers=["X-Request-ID", "Retry-After"],
    max_age=600,
)
if settings.ALLOWED_HOSTS:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)
app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

# Error handlers
register_error_handlers(app)


@app.get("", include_in_schema=False)
@app.get("/", include_in_schema=False)
def root_index() -> dict[str, str]:
    """Root endpoint showing API metadata and documentation locations."""
    info = {"name": settings.PROJECT_NAME, "status": "online", "health_url": "/health"}
    if _docs:  # version, docs and API prefix are only advertised where docs are enabled
        info.update(
            version=settings.VERSION,
            docs_url=f"{settings.API_V1_PREFIX}/docs",
            scalar_url=f"{settings.API_V1_PREFIX}/scalar",
            api_v1=settings.API_V1_PREFIX,
        )
    return info


if _docs:

    @app.get("/docs", include_in_schema=False)
    def docs_shortcut() -> RedirectResponse:
        """Shortcut redirect to versioned Swagger documentation."""
        return RedirectResponse(url=f"{settings.API_V1_PREFIX}/docs")

    @app.get("/scalar", include_in_schema=False)
    def scalar_shortcut() -> RedirectResponse:
        """Shortcut redirect to versioned Scalar API reference."""
        return RedirectResponse(url=f"{settings.API_V1_PREFIX}/scalar")

    @app.get(f"{settings.API_V1_PREFIX}/scalar", include_in_schema=False)
    def scalar_docs() -> HTMLResponse:
        """Render interactive Scalar API reference backed by the OpenAPI schema."""
        return get_scalar_api_reference(
            openapi_url=app.openapi_url,
            title=f"{settings.PROJECT_NAME} - Scalar API Reference",
        )


# Every non-auth router passes the default-deny role policy (see app/core/rbac.py)
_RBAC = [Depends(enforce_role_policy)]

# Include Routers
# Root health probe (e.g. for docker / load balancer)
app.include_router(health_router)
# Versioned API routes
app.include_router(health_router, prefix=settings.API_V1_PREFIX)
app.include_router(auth_router, prefix=settings.API_V1_PREFIX)
app.include_router(users_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(files_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
# Territory Master first so /masters/territory-master/{id} wins over the generic /masters/{type}/{id}
app.include_router(territory_master_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(masters_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(hierarchy_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(territories_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(customers_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(customer_assignments_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(attendance_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(dashboard_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(navigation_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(dcr_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(reviews_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(approvals_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(tours_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(employee_areas_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(tourplan_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(leaves_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(tasks_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(notifications_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
# Without _RBAC, which works on HTTP requests only: the socket signs the user in itself and accepts no commands
app.include_router(notifications_ws_router, prefix=settings.API_V1_PREFIX)
app.include_router(reports_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(workflow_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(settings_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(audit_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(mappings_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(company_profile_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(meetings_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(deviations_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(holidays_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(admin_visits_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(releases_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(app_version_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
app.include_router(security_router, prefix=settings.API_V1_PREFIX, dependencies=_RBAC)
