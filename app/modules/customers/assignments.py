"""Customer assignment service: Admin assigns Doctors/Chemists/Stockists to an MR or Manager.

One active assignment per customer (the database enforces it too); reassigning closes the old row and adds a
new one, so the complete history is kept. ``created_by`` on the customer is never touched.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import and_, false, func, or_, select, true
from sqlalchemy.orm import Session

from app.core.rbac import ADMIN_ROLES
from app.db.mixins import utc_now
from app.modules.customers.assignment_schemas import (
    AssignmentCreate,
    AssignmentResponse,
    AssignmentSummary,
    EmployeeCustomerSummary,
    ManagerCustomerBreakdown,
    UnassignedCustomerItem,
)
from app.modules.customers.models import Chemist, CustomerAssignment, Doctor, Stockist
from app.modules.customers.naming import doctor_display_name
from app.modules.dcr.models import DcrVisit
from app.modules.notifications.events import customer_assignment_changed, customer_created
from app.modules.users.models import ManagerMRAssignment, Role, User

ASSIGNABLE_ROLES = ("MR", "MANAGER")
# customer_type -> (model, FK column name on the assignment, customer display-name column, visit FK name)
KINDS = {
    "DOCTOR": (Doctor, "doctor_id", "full_name", "doctor_id"),
    "CHEMIST": (Chemist, "chemist_id", "shop_name", "chemist_id"),
    "STOCKIST": (Stockist, "stockist_id", "agency_name", "stockist_id"),
}


_IN_CHUNK = 1000  # SQL Server allows at most 2,100 parameters per statement


def _live_customer():
    """SQL condition: the assignment's doctor/chemist/stockist still exists (is not soft-deleted).

    A customer deleted after it was assigned (e.g. by a master re-import) is hidden from MRs and Managers, so its
    still-open assignment must not be shown or counted as a current one. Its history stays visible.
    """
    return or_(*[
        and_(
            CustomerAssignment.customer_type == ctype,
            getattr(CustomerAssignment, fk).in_(select(model.id).where(model.is_deleted == false())),
        )
        for ctype, (model, fk, _, _) in KINDS.items()
    ])


def active_assignment_count(db: Session, employee_id: int) -> int:
    """Number of customers currently assigned to ``employee_id`` (used to block deactivation, D3)."""
    return (
        db.query(func.count(CustomerAssignment.id))
        .filter(CustomerAssignment.employee_id == employee_id, CustomerAssignment.is_active == true())
        .scalar()
        or 0
    )


class CustomerAssignmentService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ------------------------------------------------------------------ guards
    @staticmethod
    def require_admin(user: User) -> None:
        if not user.role or user.role.code not in ADMIN_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an Admin can manage customer assignments")

    def _customer(self, ctype: str, customer_id: int):
        model = KINDS[ctype][0]
        row = self.db.get(model, customer_id)
        if row is None or row.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"{ctype.title()} {customer_id} not found")
        return row

    def _employee(self, employee_id: int) -> User:
        user = self.db.get(User, employee_id)
        if user is None or user.is_deleted:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"User {employee_id} not found")
        if not user.role or user.role.code not in ASSIGNABLE_ROLES:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Customers can only be assigned to an MR or a Manager")
        if not user.is_active:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Cannot assign a customer to an inactive user")
        return user

    def _active_row(self, ctype: str, customer_id: int) -> CustomerAssignment | None:
        column = getattr(CustomerAssignment, KINDS[ctype][1])
        return (
            self.db.query(CustomerAssignment)
            .filter(column == customer_id, CustomerAssignment.is_active == true())
            .first()
        )

    # ------------------------------------------------------------------ writes
    def assign(self, payload: AssignmentCreate, admin: User) -> AssignmentResponse:
        self.require_admin(admin)
        customer = self._customer(payload.customer_type, payload.customer_id)
        employee = self._employee(payload.employee_id)
        current = self._active_row(payload.customer_type, payload.customer_id)
        now = utc_now()
        if current is not None:
            if current.employee_id == employee.id:
                raise HTTPException(status.HTTP_409_CONFLICT, "Customer is already assigned to this employee")
            self._close(current, admin, now, None)
            self.db.flush()  # the old row must be closed before the new active one is inserted
        row = self._new_row(payload.customer_type, payload.customer_id, employee.id, admin.id, "ADMIN", now, payload.notes)
        self.db.add(row)
        self.db.flush()
        customer_assignment_changed(
            self.db, payload.customer_type, payload.customer_id, self._label(payload.customer_type, customer), admin,
            assignee=employee, assignment_id=row.id,
            previous=self.db.get(User, current.employee_id) if current else None,
            closed_assignment_id=current.id if current else None,
        )
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    def close(self, assignment_id: int, admin: User, notes: str | None = None) -> AssignmentResponse:
        self.require_admin(admin)
        row = self.db.get(CustomerAssignment, assignment_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"Assignment {assignment_id} not found")
        if not row.is_active:
            raise HTTPException(status.HTTP_409_CONFLICT, "Assignment is already closed")
        self._close(row, admin, utc_now(), notes)
        model, fk, _, _ = KINDS[row.customer_type]
        customer_id = getattr(row, fk)
        customer_assignment_changed(
            self.db, row.customer_type, customer_id, self._label(row.customer_type, self.db.get(model, customer_id)),
            admin, previous=self.db.get(User, row.employee_id), closed_assignment_id=row.id,
        )
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    @staticmethod
    def _label(ctype: str, customer) -> str:
        """The customer's name as shown in notifications."""
        name = getattr(customer, KINDS[ctype][2], None)
        return doctor_display_name(name) if ctype == "DOCTOR" else (name or ctype.title())

    def notify_created(self, ctype: str, customer, creator: User) -> None:
        customer_created(self.db, ctype, customer.id, self._label(ctype, customer), creator)

    def auto_assign_on_create(self, ctype: str, customer, creator: User) -> None:
        """D1: a customer an MR/Manager registers is assigned to that creator (same transaction as the create)."""
        if not creator.role or creator.role.code not in ASSIGNABLE_ROLES:
            return  # Admin-created customers stay unassigned until Admin assigns them
        self.db.add(self._new_row(ctype, customer.id, creator.id, creator.id, "ON_CREATE", utc_now(), None))
        self.db.flush()

    @staticmethod
    def _new_row(ctype: str, customer_id: int, employee_id: int, by: int, source: str, now: datetime, notes: str | None):
        return CustomerAssignment(
            customer_type=ctype,
            employee_id=employee_id,
            assigned_by=by,
            assigned_at=now,
            assignment_source=source,
            notes=notes,
            is_active=True,
            created_by=by,
            **{KINDS[ctype][1]: customer_id},
        )

    @staticmethod
    def _close(row: CustomerAssignment, admin: User, now: datetime, notes: str | None) -> None:
        row.is_active = False
        row.unassigned_at = now
        row.unassigned_by = admin.id
        row.updated_by = admin.id
        if notes:
            row.notes = notes

    # ------------------------------------------------------------------ reads
    def _to_response(self, a: CustomerAssignment) -> AssignmentResponse:
        ctype = a.customer_type
        model, fk, name_col, _ = KINDS[ctype]
        cid = getattr(a, fk)
        cust = self.db.get(model, cid)
        emp = self.db.get(User, a.employee_id)
        by = self.db.get(User, a.assigned_by)
        return AssignmentResponse(
            id=a.id, customer_type=ctype, customer_id=cid,
            customer_code=getattr(cust, "code", None), customer_name=getattr(cust, name_col, None),
            employee_id=a.employee_id, employee_name=emp.full_name if emp else None,
            employee_role=emp.role.code if emp and emp.role else None,
            assigned_by_id=a.assigned_by, assigned_by_name=by.full_name if by else None,
            assigned_at=a.assigned_at, unassigned_at=a.unassigned_at, unassigned_by_id=a.unassigned_by,
            is_active=bool(a.is_active), assignment_source=a.assignment_source, notes=a.notes,
        )

    def list(self, admin: User, *, status_filter: str = "active", employee_id: int | None = None,
             customer_type: str | None = None, customer_id: int | None = None,
             skip: int = 0, limit: int = 100) -> list[AssignmentResponse]:
        self.require_admin(admin)
        q = self.db.query(CustomerAssignment)
        if status_filter == "active":
            q = q.filter(CustomerAssignment.is_active == true(), _live_customer())
        elif status_filter == "closed":
            q = q.filter(CustomerAssignment.is_active == false())
        if employee_id is not None:
            q = q.filter(CustomerAssignment.employee_id == employee_id)
        if customer_type:
            q = q.filter(CustomerAssignment.customer_type == customer_type)
            if customer_id is not None:
                q = q.filter(getattr(CustomerAssignment, KINDS[customer_type][1]) == customer_id)
        rows = q.order_by(CustomerAssignment.assigned_at.desc(), CustomerAssignment.id.desc()).offset(skip).limit(limit).all()
        held = self._preload(rows)  # noqa: F841 - keeps pre-loaded rows alive in the identity map
        return [self._to_response(r) for r in rows]

    def _preload(self, rows: list[CustomerAssignment]) -> list:
        """Load the customers and users a page of assignments references, one query per table.

        ``_to_response`` keeps using ``db.get``; with the rows already in the session those are
        identity-map hits instead of one SELECT per row. Returns the loaded objects so the caller
        can hold strong references to them (the identity map is weak).
        """
        held: list = []
        wanted: dict[type, set[int]] = defaultdict(set)
        for a in rows:
            model, fk, _, _ = KINDS[a.customer_type]
            cid = getattr(a, fk)
            if cid is not None:
                wanted[model].add(cid)
            for uid in (a.employee_id, a.assigned_by):
                if uid is not None:
                    wanted[User].add(uid)
        for model, ids in wanted.items():
            seq = list(ids)
            for i in range(0, len(seq), _IN_CHUNK):
                held.extend(self.db.query(model).filter(model.id.in_(seq[i : i + _IN_CHUNK])).all())
        return held

    def history(self, admin: User, customer_type: str, customer_id: int) -> list[AssignmentResponse]:
        return self.list(admin, status_filter="all", customer_type=customer_type, customer_id=customer_id, limit=500)

    def unassigned(self, admin: User, *, customer_type: str | None = None, skip: int = 0,
                   limit: int = 100) -> list[UnassignedCustomerItem]:
        """Customers with no active assignment, with what the Admin needs to decide (origin, visit history)."""
        self.require_admin(admin)
        items: list[UnassignedCustomerItem] = []
        for ctype, (model, fk, name_col, visit_fk) in KINDS.items():
            if customer_type and customer_type != ctype:
                continue
            column = getattr(CustomerAssignment, fk)
            assigned = self.db.query(column).filter(column.isnot(None), CustomerAssignment.is_active == true())
            rows = (
                self.db.query(model)
                .filter(model.is_deleted == false(), ~model.id.in_(assigned))
                .order_by(model.id)
                .all()
            )
            ids = [r.id for r in rows]
            vcol = getattr(DcrVisit, visit_fk)
            visit_stats = {}
            if ids:
                visit_stats = {
                    r[0]: (r[1], r[2], r[3])
                    for r in self.db.query(vcol, func.count(DcrVisit.id), func.max(DcrVisit.dcr_date),
                                           func.count(func.distinct(DcrVisit.user_id)))
                    .filter(vcol.in_(ids), DcrVisit.deleted_at.is_(None)).group_by(vcol)
                }
            creators = {u.id: u for u in self.db.query(User).filter(User.id.in_({r.created_by for r in rows if r.created_by}))} if rows else {}
            for r in rows:
                creator = creators.get(r.created_by) if r.created_by else None
                if r.created_by is None:
                    origin = "SEED/IMPORT (no creator)"
                elif creator is None or creator.role is None:
                    origin = "CREATED BY UNKNOWN USER"
                elif creator.role.code in ADMIN_ROLES:
                    origin = "CREATED BY ADMIN"
                else:
                    origin = f"CREATED BY {creator.role.code}"
                count, last, visitors = visit_stats.get(r.id, (0, None, 0))
                items.append(UnassignedCustomerItem(
                    customer_type=ctype, customer_id=r.id, customer_code=r.code, customer_name=getattr(r, name_col),
                    customer_is_active=bool(r.is_active), original_creator_id=r.created_by,
                    original_creator=creator.full_name if creator else None, origin=origin,
                    visit_count=count, last_visit_date=last, distinct_visitors=visitors,
                ))
        items.sort(key=lambda i: (i.customer_type, i.customer_id))
        return items[skip: skip + limit]

    def summary(self, admin: User) -> AssignmentSummary:
        """Per-employee totals plus, for each Manager, direct customers vs those of their current MRs."""
        self.require_admin(admin)
        active = self.db.query(CustomerAssignment).filter(CustomerAssignment.is_active == true(), _live_customer()).all()
        by_emp: dict[int, list[CustomerAssignment]] = defaultdict(list)
        for a in active:
            by_emp[a.employee_id].append(a)

        def counts(rows: list[CustomerAssignment]) -> tuple[int, int, int]:
            return (sum(r.customer_type == "DOCTOR" for r in rows), sum(r.customer_type == "CHEMIST" for r in rows),
                    sum(r.customer_type == "STOCKIST" for r in rows))

        employees = (
            self.db.query(User).join(Role, Role.id == User.role_id)
            .filter(Role.code.in_(ASSIGNABLE_ROLES), User.is_deleted == false()).order_by(Role.code, User.full_name).all()
        )
        emp_out, mgr_out = [], []
        for u in employees:
            d, c, s = counts(by_emp.get(u.id, []))
            code = getattr(getattr(u, "employee_profile", None), "reg_code", None) or getattr(u, "registration_code", None)
            emp_out.append(EmployeeCustomerSummary(employee_id=u.id, employee_name=u.full_name, registration_code=code,
                                                   role=u.role.code, total_doctors=d, total_chemists=c,
                                                   total_stockists=s, total_customers=d + c + s))
        team: dict[int, set[int]] = defaultdict(set)
        for link in self.db.query(ManagerMRAssignment).filter(
            ManagerMRAssignment.is_active == true(), ManagerMRAssignment.is_deleted == false(),
            ManagerMRAssignment.unassigned_at.is_(None),
        ):
            team[link.manager_id].add(link.mr_id)
        for u in employees:
            if u.role.code != "MANAGER":
                continue
            direct = by_emp.get(u.id, [])
            via_rows = {a.id: a for mr in team.get(u.id, ()) for a in by_emp.get(mr, [])}
            dd, dc, ds = counts(direct)
            vd, vc, vs = counts(list(via_rows.values()))
            distinct = {a.id for a in direct} | set(via_rows)
            mgr_out.append(ManagerCustomerBreakdown(
                manager_id=u.id, manager_name=u.full_name, direct_doctors=dd, direct_chemists=dc, direct_stockists=ds,
                direct_total=len(direct), via_mr_doctors=vd, via_mr_chemists=vc, via_mr_stockists=vs,
                via_mr_total=len(via_rows), grand_total_distinct=len(distinct)))
        return AssignmentSummary(employees=emp_out, managers=mgr_out, unassigned_total=len(self.unassigned(admin, limit=10**9)))
