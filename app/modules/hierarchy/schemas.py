"""Pydantic schemas for the Territory Hierarchy."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class MappingInput(BaseModel):
    """Add / change a mapping. ``manager_id`` is required when the employee is an MR."""

    employee_id: int
    territory_id: int = Field(..., description="Territory Master id")
    manager_id: int | None = None
    parent_territory_id: int | None = None
    ref_territory_id: int | None = None
    designation_id: int | None = None
    ref_code: str | None = Field(default=None, max_length=50)
    location_enabled: bool = False
    is_live_trackable: bool = False
    geofence_enabled: bool = False
    effective_from: datetime | None = None


class TerritoryRef(BaseModel):
    id: int
    code: str
    name: str


class PersonRef(BaseModel):
    id: int
    name: str
    reg_code: str | None = None
    role: str | None = None


class AssignmentStatus(BaseModel):
    """Field-readiness of one employee. ``status``: ACTIVE, PENDING or NOT_REQUIRED (admin)."""

    status: str
    reasons: list[str] = []
    message: str | None = None
    enforced: bool = False
    mapping_id: int | None = None
    manager: PersonRef | None = None
    territory: TerritoryRef | None = None
    parent_territory: TerritoryRef | None = None
    is_live_trackable: bool = False
    geofence_enabled: bool = False


class MappingResponse(BaseModel):
    id: int
    employee: PersonRef
    territory: TerritoryRef
    parent_territory: TerritoryRef | None = None
    ref_territory: TerritoryRef | None = None
    manager: PersonRef | None = None
    designation_id: int | None = None
    designation: str | None = None
    ref_code: str | None = None
    location_enabled: bool = False
    is_live_trackable: bool
    geofence_enabled: bool
    effective_from: datetime | None = None
    assigned_at: datetime
    unassigned_at: datetime | None = None
    is_active: bool
    status: str  # ACTIVE | PENDING | CLOSED


class MappingPage(BaseModel):
    items: list[MappingResponse]
    total: int
    page: int
    page_size: int
    pages: int


class TreeNode(BaseModel):
    """One node of the organisation tree (company root, manager or MR)."""

    key: str
    kind: str  # COMPANY | EMPLOYEE
    user_id: int | None = None
    name: str
    reg_code: str | None = None
    role: str | None = None
    designation: str | None = None
    territory: TerritoryRef | None = None
    parent_territory: TerritoryRef | None = None
    status: str | None = None  # ACTIVE | PENDING
    reasons: list[str] = []
    is_match: bool = False
    children: list[TreeNode] = []


class TreeResponse(BaseModel):
    total: int
    active: int
    pending: int
    root: TreeNode
    matched: int = 0


class PendingEmployee(BaseModel):
    user_id: int
    name: str
    reg_code: str | None = None
    role: str
    reasons: list[str]
    manager: PersonRef | None = None
    territory: TerritoryRef | None = None


TreeNode.model_rebuild()
