"""Employee area assignment service (Admin only) plus the read helpers the Tour Plan relies on."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import func, true
from sqlalchemy.orm import Session

from app.core.visibility import ADMIN_CODES
from app.db.mixins import utc_now
from app.modules.audit.service import AuditService
from app.modules.employee_areas.models import EmployeeAreaAssignment
from app.modules.employee_areas.schemas import (
    AreaAssignmentCreate,
    AreaAssignmentCreateResult,
    AreaAssignmentGap,
    AreaAssignmentItemResult,
    AreaAssignmentResponse,
    AreaRef,
)
from app.modules.masters.models import Area, City, District, State
from app.modules.users.models import Role, User

ASSIGNABLE_ROLES = ("MR", "MANAGER")


def _role(user: User) -> str:
    return user.role.code if user.role else ""


def area_refs(db: Session, area_ids: set[int] | list[int]) -> dict[int, AreaRef]:
    """Bulk-load the State/District/City/Area hierarchy for the given area ids."""
    ids = {i for i in area_ids if i is not None}
    if not ids:
        return {}
    rows = (
        db.query(Area, City, State, District)
        .join(City, City.id == Area.city_id)
        .join(State, State.id == City.state_id)
        .outerjoin(District, District.id == City.district_id)
        .filter(Area.id.in_(ids))
        .all()
    )
    return {
        a.id: AreaRef(
            id=a.id, name=a.name.strip(), pincode=a.pincode, city_id=c.id, city=c.name.strip(),
            district_id=d.id if d else None, district=d.name.strip() if d else None,
            state_id=s.id, state=s.name.strip(),
        )
        for a, c, s, d in rows
    }


def usable_area(db: Session, area_id: int) -> Area | None:
    """An area that exists in the master data and is neither inactive nor deleted."""
    area = db.get(Area, area_id)
    if area is None or area.is_deleted or not area.is_active:
        return None
    return area


def active_assigned_area_ids(db: Session, employee_id: int) -> set[int]:
    """Areas the employee holds RIGHT NOW: an open assignment, an active employee and an active area.

    This is the one rule every Tour Plan and visit check uses; nothing else makes an area "assigned".
    """
    rows = (
        db.query(EmployeeAreaAssignment.area_id)
        .join(Area, Area.id == EmployeeAreaAssignment.area_id)
        .join(User, User.id == EmployeeAreaAssignment.employee_id)
        .filter(
            EmployeeAreaAssignment.employee_id == employee_id,
            EmployeeAreaAssignment.is_active == true(),
            EmployeeAreaAssignment.is_deleted == False,  # noqa: E712
            Area.is_active == true(),
            Area.is_deleted == False,  # noqa: E712
            User.is_active == true(),
            User.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    return {r[0] for r in rows}


class EmployeeAreaService:
    def __init__(self, db: Session) -> None:
        self.db = db

    @staticmethod
    def require_admin(user: User) -> None:
        if _role(user) not in ADMIN_CODES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an Admin can manage employee area assignments")

    def _employee(self, employee_id: int) -> User:
        user = self.db.get(User, employee_id)
        if user is None or user.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Employee {employee_id} not found")
        if _role(user) not in ASSIGNABLE_ROLES:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Areas can only be assigned to an MR or a Manager")
        if not user.is_active:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Cannot assign areas to an inactive employee")
        return user

    # ------------------------------------------------------------------ writes
    def assign(self, payload: AreaAssignmentCreate, admin: User, *, commit: bool = True) -> AreaAssignmentCreateResult:
        self.require_admin(admin)
        employee = self._employee(payload.employee_id)
        held = active_assigned_area_ids(self.db, employee.id)
        seen: set[int] = set()
        results: list[AreaAssignmentItemResult] = []
        for area_id in payload.area_ids:
            if area_id in seen:
                continue
            seen.add(area_id)
            if usable_area(self.db, area_id) is None:
                results.append(AreaAssignmentItemResult(
                    area_id=area_id, status="REJECTED", reason="Area does not exist or is inactive"))
                continue
            if area_id in held:
                existing = (
                    self.db.query(EmployeeAreaAssignment)
                    .filter(
                        EmployeeAreaAssignment.employee_id == employee.id,
                        EmployeeAreaAssignment.area_id == area_id,
                        EmployeeAreaAssignment.is_active == true(),
                    )
                    .first()
                )
                results.append(AreaAssignmentItemResult(
                    area_id=area_id, status="ALREADY_ASSIGNED", assignment_id=existing.id if existing else None))
                continue
            row = EmployeeAreaAssignment(
                employee_id=employee.id, area_id=area_id, assigned_by=admin.id,
                assigned_at=utc_now(), notes=(payload.notes or "").strip() or None, created_by=admin.id,
            )
            self.db.add(row)
            self.db.flush()
            AuditService.record(
                self.db, user_id=admin.id, module="EMPLOYEE_AREA", action="ASSIGN",
                entity_type="EmployeeAreaAssignment", entity_id=str(row.id),
                summary=f"Assigned area {area_id} to employee {employee.id}",
            )
            results.append(AreaAssignmentItemResult(area_id=area_id, status="ASSIGNED", assignment_id=row.id))
        if commit:
            self.db.commit()
        return AreaAssignmentCreateResult(employee_id=employee.id, results=results)

    def unassign(self, assignment_id: int, admin: User, notes: str | None) -> AreaAssignmentResponse:
        self.require_admin(admin)
        row = self.db.get(EmployeeAreaAssignment, assignment_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Assignment not found")
        if not row.is_active:
            raise HTTPException(status.HTTP_409_CONFLICT, "This assignment is already closed")
        row.is_active = False
        row.unassigned_at = utc_now()
        row.unassigned_by = admin.id
        row.updated_by = admin.id
        row.row_version = (row.row_version or 1) + 1
        if notes and notes.strip():
            row.notes = notes.strip()
        AuditService.record(
            self.db, user_id=admin.id, module="EMPLOYEE_AREA", action="UNASSIGN",
            entity_type="EmployeeAreaAssignment", entity_id=str(row.id),
            summary=f"Unassigned area {row.area_id} from employee {row.employee_id}",
        )
        self.db.commit()
        return self._respond([row])[0]

    # ------------------------------------------------------------------ reads
    def list(
        self, admin: User, *, status_filter: str, employee_id: int | None, area_id: int | None,
        state_id: int | None, city_id: int | None, skip: int, limit: int,
    ) -> list[AreaAssignmentResponse]:
        self.require_admin(admin)
        q = self.db.query(EmployeeAreaAssignment)
        if status_filter == "active":
            q = q.filter(EmployeeAreaAssignment.is_active == true())
        elif status_filter == "closed":
            q = q.filter(EmployeeAreaAssignment.is_active == False)  # noqa: E712
        if employee_id is not None:
            q = q.filter(EmployeeAreaAssignment.employee_id == employee_id)
        if area_id is not None:
            q = q.filter(EmployeeAreaAssignment.area_id == area_id)
        if state_id is not None or city_id is not None:
            q = q.join(Area, Area.id == EmployeeAreaAssignment.area_id).join(City, City.id == Area.city_id)
            if city_id is not None:
                q = q.filter(City.id == city_id)
            if state_id is not None:
                q = q.filter(City.state_id == state_id)
        rows = q.order_by(EmployeeAreaAssignment.id.desc()).offset(skip).limit(limit).all()
        return self._respond(rows)

    def gaps(self, admin: User) -> list[AreaAssignmentGap]:
        """Active MR / Manager employees who hold no area at all (they cannot plan until Admin assigns one)."""
        self.require_admin(admin)
        held = (
            self.db.query(EmployeeAreaAssignment.employee_id)
            .filter(EmployeeAreaAssignment.is_active == true())
            .group_by(EmployeeAreaAssignment.employee_id)
            .subquery()
        )
        rows = (
            self.db.query(User, Role.code)
            .join(Role, Role.id == User.role_id)
            .outerjoin(held, held.c.employee_id == User.id)
            .filter(
                Role.code.in_(ASSIGNABLE_ROLES),
                User.is_active == true(),
                User.is_deleted == False,  # noqa: E712
                held.c.employee_id.is_(None),
            )
            .order_by(func.lower(User.full_name))
            .all()
        )
        return [
            AreaAssignmentGap(employee_id=u.id, employee_name=u.full_name, employee_code=u.registration_code, role=code)
            for u, code in rows
        ]

    def _respond(self, rows: list[EmployeeAreaAssignment]) -> list[AreaAssignmentResponse]:
        user_ids = {r.employee_id for r in rows} | {r.assigned_by for r in rows} | {
            r.unassigned_by for r in rows if r.unassigned_by
        }
        users = {u.id: u for u in self.db.query(User).filter(User.id.in_(user_ids))} if user_ids else {}
        refs = area_refs(self.db, {r.area_id for r in rows})
        out: list[AreaAssignmentResponse] = []
        for r in rows:
            emp = users.get(r.employee_id)
            out.append(AreaAssignmentResponse(
                id=r.id, employee_id=r.employee_id,
                employee_name=emp.full_name if emp else None,
                employee_code=emp.registration_code if emp else None,
                employee_role=_role(emp) if emp else None,
                area=refs.get(r.area_id), is_active=r.is_active, assigned_at=r.assigned_at,
                assigned_by=r.assigned_by,
                assigned_by_name=users[r.assigned_by].full_name if r.assigned_by in users else None,
                unassigned_at=r.unassigned_at, unassigned_by=r.unassigned_by,
                unassigned_by_name=users[r.unassigned_by].full_name if r.unassigned_by in users else None,
                notes=r.notes,
            ))
        return out
