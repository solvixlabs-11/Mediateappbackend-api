"""Territory Master: its own table (``territory_masters``) and REST endpoints.

Fields: Code, Name, Remarks, Is Pool, Ref. Unique Code. This is separate from the operational
``territories`` table (HQ / state / area assignments) and does not change it.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, require_permission
from app.db.session import get_db
from app.modules.masters.models import TerritoryMaster
from app.modules.users.models import User

router = APIRouter(prefix="/masters/territory-master", tags=["Territory Master"])

SEARCH_FIELDS = ("code", "name", "remarks", "ref_unique_code")
GRID_COLUMNS = ["sr_no", "code", "name", "remarks", "is_pool", "ref_unique_code"]


class TerritoryMasterResponse(BaseModel):
    """One territory master record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    remarks: str | None = None
    is_pool: bool
    ref_unique_code: str | None = None
    is_active: bool
    created_at: datetime


class TerritoryMasterRow(TerritoryMasterResponse):
    """Grid row: the record plus its serial number."""

    sr_no: int


class TerritoryMasterPage(BaseModel):
    """Paginated, searchable territory master list."""

    items: list[TerritoryMasterRow]
    total: int
    page: int
    page_size: int
    pages: int
    showing_from: int
    showing_to: int
    search_fields: list[str]
    columns: list[str]


class TerritoryMasterCreate(BaseModel):
    """Payload to create a territory master record."""

    code: str = Field(..., min_length=1, max_length=50)
    name: str = Field(..., min_length=1, max_length=150)
    remarks: str | None = Field(default=None, max_length=255)
    is_pool: bool = False
    ref_unique_code: str | None = Field(default=None, max_length=50)
    is_active: bool = True


class TerritoryMasterUpdate(BaseModel):
    """Payload to update a territory master record (all fields optional)."""

    code: str | None = Field(default=None, min_length=1, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=150)
    remarks: str | None = Field(default=None, max_length=255)
    is_pool: bool | None = None
    ref_unique_code: str | None = Field(default=None, max_length=50)
    is_active: bool | None = None


def _blank_to_none(value: str | None) -> str | None:
    return value if value and value.strip() else None


def _get_or_404(db: Session, record_id: int) -> TerritoryMaster:
    row = (
        db.query(TerritoryMaster)
        .filter(TerritoryMaster.id == record_id, TerritoryMaster.is_deleted == False)  # noqa: E712
        .first()
    )
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Territory {record_id} not found")
    return row


@router.get("", response_model=TerritoryMasterPage, summary="List territory master (search, filter, paginate)")
def list_territory_master(
    search: str | None = Query(default=None, description="Text to search for"),
    search_by: str | None = Query(
        default=None, description="Limit search to one field: code, name, remarks or ref_unique_code"
    ),
    is_pool: bool | None = Query(default=None, description="Only pool (true) or non-pool (false)"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=500),
    active_only: bool = Query(default=True),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TerritoryMasterPage:
    """Territory grid data read from the database, with pagination totals."""
    if search_by and search_by not in SEARCH_FIELDS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"search_by must be one of {list(SEARCH_FIELDS)}"
        )
    query = db.query(TerritoryMaster).filter(TerritoryMaster.is_deleted == False)  # noqa: E712
    if active_only:
        query = query.filter(TerritoryMaster.is_active == True)  # noqa: E712
    if is_pool is not None:
        query = query.filter(TerritoryMaster.is_pool == is_pool)
    if search and search.strip():
        like = f"%{search.strip()}%"
        cols = {f: getattr(TerritoryMaster, f) for f in SEARCH_FIELDS}
        if search_by:
            query = query.filter(cols[search_by].ilike(like))
        else:
            query = query.filter(or_(*(c.ilike(like) for c in cols.values())))
    total = query.count()
    offset = (page - 1) * page_size
    rows = (
        query.order_by(TerritoryMaster.sort_order.asc(), TerritoryMaster.id.asc())
        .offset(offset)
        .limit(page_size)
        .all()
    )
    items = [
        TerritoryMasterRow(**TerritoryMasterResponse.model_validate(r).model_dump(), sr_no=offset + i)
        for i, r in enumerate(rows, start=1)
    ]
    return TerritoryMasterPage(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=(total + page_size - 1) // page_size,
        showing_from=offset + 1 if items else 0,
        showing_to=offset + len(items),
        search_fields=list(SEARCH_FIELDS),
        columns=GRID_COLUMNS,
    )


@router.get("/{record_id}", response_model=TerritoryMasterResponse, summary="Get one territory master record")
def get_territory_master(
    record_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TerritoryMaster:
    return _get_or_404(db, record_id)


@router.post(
    "",
    response_model=TerritoryMasterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create territory master record (Admin)",
)
def create_territory_master(
    payload: TerritoryMasterCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> TerritoryMaster:
    code = payload.code.strip()
    existing = db.query(TerritoryMaster).filter(TerritoryMaster.code == code).first()
    if existing and not existing.is_deleted:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Territory code '{code}' already exists")
    max_order = db.query(TerritoryMaster.sort_order).order_by(TerritoryMaster.sort_order.desc()).first()
    values = {
        "code": code,
        "name": payload.name.strip(),
        "remarks": _blank_to_none(payload.remarks),
        "is_pool": payload.is_pool,
        "ref_unique_code": _blank_to_none(payload.ref_unique_code),
        "is_active": payload.is_active,
        "is_deleted": False,
        "updated_by": current_user.id,
    }
    if existing:  # revive a previously deleted code
        row = existing
        for key, value in values.items():
            setattr(row, key, value)
    else:
        row = TerritoryMaster(
            **values,
            sort_order=(max_order[0] if max_order else 0) + 1,
            created_by=current_user.id,
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.put("/{record_id}", response_model=TerritoryMasterResponse, summary="Update territory master record (Admin)")
def update_territory_master(
    record_id: int,
    payload: TerritoryMasterUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> TerritoryMaster:
    row = _get_or_404(db, record_id)
    data = payload.model_dump(exclude_unset=True)
    if "code" in data:
        code = data["code"].strip()
        clash = (
            db.query(TerritoryMaster)
            .filter(TerritoryMaster.code == code, TerritoryMaster.id != row.id)
            .first()
        )
        if clash:
            raise HTTPException(status.HTTP_409_CONFLICT, f"Territory code '{code}' already exists")
        row.code = code
    if "name" in data:
        row.name = data["name"].strip()
    if "remarks" in data:
        row.remarks = _blank_to_none(data["remarks"])
    if "ref_unique_code" in data:
        row.ref_unique_code = _blank_to_none(data["ref_unique_code"])
    if data.get("is_pool") is not None:
        row.is_pool = data["is_pool"]
    if data.get("is_active") is not None:
        row.is_active = data["is_active"]
    row.updated_by = current_user.id
    db.commit()
    db.refresh(row)
    return row


@router.delete("/{record_id}", summary="Delete territory master record (Admin)")
def delete_territory_master(
    record_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_permission("users:write")),
) -> dict[str, str]:
    row = _get_or_404(db, record_id)
    row.is_deleted = True
    row.is_active = False
    row.updated_by = current_user.id
    db.commit()
    return {"status": "success", "message": f"Territory {record_id} deleted successfully"}
