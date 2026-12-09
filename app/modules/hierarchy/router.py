"""Territory Hierarchy REST endpoints."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, require_permission
from app.db.session import get_db
from app.modules.hierarchy.schemas import (
    AssignmentStatus,
    MappingInput,
    MappingPage,
    MappingResponse,
    PendingEmployee,
    TreeResponse,
)
from app.modules.hierarchy.service import HierarchyService
from app.modules.users.models import User

router = APIRouter(prefix="/hierarchy", tags=["Territory Hierarchy"])

_WRITE = require_permission("users:manage_roles")  # Admin only; Managers/MR never modify the hierarchy


@router.get("/me", response_model=AssignmentStatus, summary="My assignment / field-readiness status")
def my_status(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> AssignmentStatus:
    """Used by web and mobile to show PENDING / ACTIVE. Never blocked for a pending employee."""
    return HierarchyService(db).status_for(current_user)


@router.get("/tree", response_model=TreeResponse, summary="Organisation tree (Admin: all, Manager: own team)")
def tree(
    status_filter: str = Query(default="all", alias="status", pattern="^(all|active|inactive)$"),
    search: str | None = Query(default=None, description="Employee name, registration code, territory name or code"),
    territory_id: int | None = Query(default=None, description="Only employees mapped at/under this Territory Master id"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TreeResponse:
    return HierarchyService(db).tree(current_user, status_filter, search, territory_id)


@router.get("/pending", response_model=list[PendingEmployee], summary="Employees waiting for an assignment")
def pending(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> list[PendingEmployee]:
    return HierarchyService(db).pending(current_user)


@router.get("/mappings", response_model=MappingPage, summary="Mappings (search, status, paging)")
def list_mappings(
    search: str | None = Query(default=None),
    status_filter: str = Query(default="active", alias="status", pattern="^(all|active|inactive)$"),
    employee_id: int | None = Query(default=None, description="With status=all this is that employee's history"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MappingPage:
    return HierarchyService(db).list_mappings(current_user, search, status_filter, employee_id, page, page_size)


@router.get("/mappings/{mapping_id}", response_model=MappingResponse, summary="One mapping")
def get_mapping(
    mapping_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> MappingResponse:
    return HierarchyService(db).get(mapping_id, current_user)


@router.post(
    "/mappings", response_model=MappingResponse, status_code=status.HTTP_201_CREATED, summary="Map an employee (Admin)"
)
def create_mapping(
    payload: MappingInput, db: Session = Depends(get_db), current_user: User = Depends(_WRITE)
) -> MappingResponse:
    return HierarchyService(db).create(payload, current_user)


@router.put("/mappings/{mapping_id}", response_model=MappingResponse, summary="Change a mapping; history is kept (Admin)")
def change_mapping(
    mapping_id: int, payload: MappingInput, db: Session = Depends(get_db), current_user: User = Depends(_WRITE)
) -> MappingResponse:
    return HierarchyService(db).change(mapping_id, payload, current_user)


@router.post("/mappings/{mapping_id}/deactivate", response_model=MappingResponse, summary="Deactivate a mapping (Admin)")
def deactivate_mapping(
    mapping_id: int, db: Session = Depends(get_db), current_user: User = Depends(_WRITE)
) -> MappingResponse:
    return HierarchyService(db).deactivate(mapping_id, current_user)


@router.post("/mappings/{mapping_id}/reactivate", response_model=MappingResponse, summary="Reactivate a closed mapping (Admin)")
def reactivate_mapping(
    mapping_id: int, db: Session = Depends(get_db), current_user: User = Depends(_WRITE)
) -> MappingResponse:
    return HierarchyService(db).reactivate(mapping_id, current_user)
