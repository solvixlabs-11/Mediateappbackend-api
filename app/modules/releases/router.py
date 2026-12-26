"""What's New API: read-only release notes. Releases are managed through ``/app-version`` (Admin only)."""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_db
from app.modules.releases.schemas import AppReleaseListResponse, AppReleaseResponse
from app.modules.releases.service import AppReleaseService
from app.modules.releases.version_service import is_admin
from app.modules.users.models import User

router = APIRouter(prefix="/releases", tags=["App Releases & What's New"])


@router.get(
    "",
    response_model=AppReleaseListResponse,
    summary="List product releases & what's new entries",
)
def list_releases(
    search: str | None = Query(None, description="Search by title, version, summary"),
    release_type: str | None = Query(None, description="Filter by release type"),
    is_published: bool | None = Query(None, description="Filter publication status"),
    target_audience: str | None = Query(None, description="Filter audience"),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Unpublished notes are visible to Admins only, whatever filter is sent."""
    if not is_admin(current_user):
        is_published = True
    return AppReleaseService.list_releases(
        db=db,
        search=search,
        release_type=release_type,
        is_published=is_published,
        target_audience=target_audience,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/latest",
    response_model=AppReleaseResponse | None,
    summary="Get latest published release note",
    dependencies=[Depends(get_current_user)],
)
def get_latest_release(
    target_audience: str | None = Query(None),
    db: Session = Depends(get_db),
):
    return AppReleaseService.get_latest(db=db, target_audience=target_audience)


@router.get(
    "/{release_id}",
    response_model=AppReleaseResponse,
    summary="Get single release details",
)
def get_release_by_id(
    release_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    record = AppReleaseService.get_by_id(db, release_id)
    if not record.is_published and not is_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=f"Release note #{release_id} not found"
        )
    return AppReleaseResponse.from_orm_model(record)
