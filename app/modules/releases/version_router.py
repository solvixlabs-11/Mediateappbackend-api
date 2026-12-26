"""App version management API.

Any signed-in user may check their version and read published releases. Everything else is Admin only, and is
refused twice: by the default-deny role policy (``core/rbac.py``, writes) and by ``require_release_admin`` here,
which also covers the Admin-only reads.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.releases.version_schemas import (
    MAX_VERSION_CODE,
    AdoptionOut,
    AdoptionState,
    Platform,
    PolicyOut,
    PolicyUpdate,
    PublishRequest,
    ReasonRequest,
    ReleaseCreate,
    ReleaseDraft,
    ReleaseOut,
    ReleasePage,
    ReleaseStatus,
    VersionCheckOut,
)
from app.modules.releases.version_service import VersionService, is_admin
from app.modules.users.models import User

router = APIRouter(prefix="/app-version", tags=["App Version Management"])


def require_release_admin(current_user: User = Depends(get_current_user)) -> User:
    if not is_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Only an Administrator can manage app releases."
        )
    return current_user


def _service(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> VersionService:
    return VersionService(db, user)


def _admin_service(db: Session = Depends(get_db), user: User = Depends(require_release_admin)) -> VersionService:
    return VersionService(db, user)


@router.get("/check", response_model=VersionCheckOut, summary="Check the installed version against the policy")
def check_version(
    platform: Platform = Query("ANDROID"),
    version_code: int | None = Query(None, ge=1, le=MAX_VERSION_CODE, description="Installed versionCode (ANDROID)"),
    service: VersionService = Depends(_service),
) -> VersionCheckOut:
    """Reads only. The version sent is used for this answer and nothing else, never for access decisions."""
    return service.check(platform, version_code)


@router.get("/releases", response_model=ReleasePage, summary="Release history")
def list_releases(
    platform: Platform | None = None,
    status_filter: ReleaseStatus | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    service: VersionService = Depends(_service),
) -> ReleasePage:
    """Admins see every status; everyone else sees published releases only."""
    return service.list_releases(platform, status_filter, page, page_size)


@router.get("/releases/{release_id}", response_model=ReleaseOut, summary="One release")
def get_release(release_id: int, service: VersionService = Depends(_service)) -> ReleaseOut:
    return service.get_release(release_id)


@router.post(
    "/releases", response_model=ReleaseOut, status_code=status.HTTP_201_CREATED, summary="Create a draft (Admin)"
)
def create_release(payload: ReleaseCreate, service: VersionService = Depends(_admin_service)) -> ReleaseOut:
    return service.create_draft(payload)


@router.put("/releases/{release_id}", response_model=ReleaseOut, summary="Edit a draft (Admin)")
def update_release(
    release_id: int, payload: ReleaseDraft, service: VersionService = Depends(_admin_service)
) -> ReleaseOut:
    return service.update_draft(release_id, payload)


@router.post("/releases/{release_id}/publish", response_model=ReleaseOut, summary="Publish a release (Admin)")
def publish_release(
    release_id: int, payload: PublishRequest, service: VersionService = Depends(_admin_service)
) -> ReleaseOut:
    """Announces a version that is already live. It does not upload anything to Google Play or deploy the web."""
    return service.publish(release_id)


@router.post("/releases/{release_id}/deactivate", response_model=ReleaseOut, summary="Withdraw a release (Admin)")
def deactivate_release(
    release_id: int, payload: ReasonRequest, service: VersionService = Depends(_admin_service)
) -> ReleaseOut:
    return service.deactivate(release_id, payload.reason)


@router.post("/releases/{release_id}/retire", response_model=ReleaseOut, summary="Retire a release (Admin)")
def retire_release(
    release_id: int, payload: ReasonRequest, service: VersionService = Depends(_admin_service)
) -> ReleaseOut:
    return service.retire(release_id, payload.reason)


@router.get("/policies", response_model=list[PolicyOut], summary="Current policy per platform (Admin)")
def list_policies(service: VersionService = Depends(_admin_service)) -> list[PolicyOut]:
    return service.policies()


@router.put("/policies/{platform}", response_model=PolicyOut, summary="Change minimum version or prompts (Admin)")
def update_policy(
    platform: Platform, payload: PolicyUpdate, service: VersionService = Depends(_admin_service)
) -> PolicyOut:
    return service.update_policy(platform, payload)


@router.get("/adoption", response_model=AdoptionOut, summary="Installed Android versions by user (Admin)")
def get_adoption(
    state: AdoptionState | None = None,
    search: str | None = Query(None, max_length=100),
    preview_minimum: int | None = Query(
        None, ge=1, le=MAX_VERSION_CODE, description="Count as if this were the minimum, before changing it"
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    service: VersionService = Depends(_admin_service),
) -> AdoptionOut:
    return service.adoption(
        state=state, search=search, preview_minimum=preview_minimum, page=page, page_size=page_size
    )
