"""Territory Hierarchy business rules: status, validation, mapping history, tree and field-work guard."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Depends
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm.util import identity_key

from app.core.dependencies import get_current_user
from app.core.errors import AppException
from app.core.visibility import ADMIN_CODES
from app.db.session import get_db
from app.modules.hierarchy.models import EmployeeTerritoryMapping as Mapping
from app.modules.hierarchy.ranks import rank_of
from app.modules.hierarchy.schemas import (
    AssignmentStatus,
    MappingInput,
    MappingPage,
    MappingResponse,
    PendingEmployee,
    PersonRef,
    TerritoryRef,
    TreeNode,
    TreeResponse,
)
from app.modules.masters.models import Designation, TerritoryMaster
from app.modules.settings.service import SettingsService
from app.modules.users.models import ManagerMRAssignment, User

ENFORCEMENT_KEY = "territory.assignment_enforcement"
PENDING_MESSAGE = "Your territory has not been assigned yet. Please contact your Admin or Manager."
FIELD_ROLES = ("MANAGER", "MR")


_IN_CHUNK = 1000  # SQL Server allows at most 2,100 parameters per statement


def _chunks(ids: list[int] | set[int]) -> list[list[int]]:
    seq = list(ids)
    return [seq[i : i + _IN_CHUNK] for i in range(0, len(seq), _IN_CHUNK)]


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _role(user: User) -> str:
    return user.role.code if user.role else ""


def _bad(detail: str, code: str = "INVALID_MAPPING", status_code: int = 422) -> AppException:
    return AppException(detail, code=code, status_code=status_code)


def _terr_ref(t: TerritoryMaster | None) -> TerritoryRef | None:
    return TerritoryRef(id=t.id, code=t.code, name=t.name.strip()) if t else None


def _person(u: User | None) -> PersonRef | None:
    if not u:
        return None
    return PersonRef(id=u.id, name=u.full_name, reg_code=u.registration_code, role=_role(u))


def enforcement_enabled(db: Session) -> bool:
    """Field-work blocking is switched by the system setting ``territory.assignment_enforcement`` (default OFF)."""
    return SettingsService(db).get_setting_value(ENFORCEMENT_KEY, "OFF").strip().upper() in ("ON", "TRUE", "1", "YES")


class HierarchyService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ------------------------------------------------------------------ lookups
    def _active_mapping(self, user_id: int) -> Mapping | None:
        return (
            self.db.query(Mapping)
            .filter(Mapping.employee_id == user_id, Mapping.is_active == True)  # noqa: E712
            .first()
        )

    def _active_link(self, mr_id: int) -> ManagerMRAssignment | None:
        return (
            self.db.query(ManagerMRAssignment)
            .filter(
                ManagerMRAssignment.mr_id == mr_id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .first()
        )

    def _territory(self, territory_id: int | None) -> TerritoryMaster | None:
        return self.db.get(TerritoryMaster, territory_id) if territory_id else None

    def _usable_user(self, user_id: int) -> User | None:
        u = self.db.get(User, user_id)
        return u if u and u.is_active and not u.is_deleted else None

    def assigned_manager(self, user: User) -> User | None:
        """The MR's current, usable Manager (active Manager–MR link, active MANAGER user), else None."""
        link = self._active_link(user.id)
        if link is None:
            return None
        manager = self.db.get(User, link.manager_id)
        if manager is None or not manager.is_active or manager.is_deleted or _role(manager) != "MANAGER":
            return None
        return manager

    # ------------------------------------------------------------------ status
    def status_for(self, user: User) -> AssignmentStatus:
        """Single source of truth for whether ``user`` may do field work."""
        enforced = enforcement_enabled(self.db)
        role = _role(user)
        if role in ADMIN_CODES:
            return AssignmentStatus(status="NOT_REQUIRED", enforced=enforced)
        mapping = self._active_mapping(user.id)
        link = self._active_link(user.id) if role == "MR" else None
        return self._build_status(user, enforced, mapping, link)

    def _statuses(self, users: list[User]) -> dict[int, AssignmentStatus]:
        """``status_for`` for many users with a fixed number of queries (same rules, same result).

        Active mappings and Manager-MR links are fetched in bulk; territories and managers are
        loaded once so the ``db.get`` calls inside ``_build_status`` are identity-map hits.
        """
        enforced = enforcement_enabled(self.db)
        field = [u for u in users if _role(u) not in ADMIN_CODES]
        ids = [u.id for u in field]
        mr_ids = [u.id for u in field if _role(u) == "MR"]
        maps: dict[int, Mapping] = {}
        links: dict[int, ManagerMRAssignment] = {}
        for chunk in _chunks(ids):
            for m in (
                self.db.query(Mapping)
                .filter(Mapping.employee_id.in_(chunk), Mapping.is_active == True)  # noqa: E712
                .order_by(Mapping.id)
            ):
                maps.setdefault(m.employee_id, m)
        for chunk in _chunks(mr_ids):
            for link in (
                self.db.query(ManagerMRAssignment)
                .filter(
                    ManagerMRAssignment.mr_id.in_(chunk),
                    ManagerMRAssignment.is_active == True,  # noqa: E712
                    ManagerMRAssignment.unassigned_at.is_(None),
                )
                .order_by(ManagerMRAssignment.id)
            ):
                links.setdefault(link.mr_id, link)
        # Strong references keep the pre-loaded rows in the (weak) identity map while statuses are built.
        terr_ids = {t for m in maps.values() for t in (m.territory_id, m.parent_territory_id) if t}
        _held_terr = self._load_many(TerritoryMaster, terr_ids)
        _held_mgr = self._load_many(User, {link.manager_id for link in links.values()})
        out = {
            u.id: (
                AssignmentStatus(status="NOT_REQUIRED", enforced=enforced)
                if _role(u) in ADMIN_CODES
                else self._build_status(u, enforced, maps.get(u.id), links.get(u.id) if _role(u) == "MR" else None)
            )
            for u in users
        }
        del _held_terr, _held_mgr
        return out

    def _load_many(self, model: type, ids: set[int]) -> list:
        """Load rows by id (skipping ones already in the session) so later ``db.get`` calls hit the identity map."""
        missing = [i for i in ids if i is not None and self.db.identity_map.get(identity_key(model, i)) is None]
        held: list = []
        for chunk in _chunks(missing):
            held.extend(self.db.query(model).filter(model.id.in_(chunk)).all())
        return held

    def _build_status(
        self, user: User, enforced: bool, mapping: Mapping | None, link: ManagerMRAssignment | None
    ) -> AssignmentStatus:
        role = _role(user)
        reasons: list[str] = []
        territory = parent = None
        manager: User | None = None
        if mapping is None:
            reasons.append("NO_TERRITORY")
        else:
            territory = self._territory(mapping.territory_id)
            parent = self._territory(mapping.parent_territory_id)
            if territory is None or territory.is_deleted or not territory.is_active:
                reasons.append("TERRITORY_INACTIVE")
            start = _aware(mapping.effective_from)
            if start is not None and start > _now():
                reasons.append("NOT_EFFECTIVE_YET")
        if role == "MR":
            if link is None:
                reasons.append("NO_MANAGER")
            else:
                manager = self.db.get(User, link.manager_id)
                if manager is None or not manager.is_active or manager.is_deleted or _role(manager) != "MANAGER":
                    reasons.append("MANAGER_INACTIVE")
        ok = not reasons
        return AssignmentStatus(
            status="ACTIVE" if ok else "PENDING",
            reasons=reasons,
            message=None if ok else PENDING_MESSAGE,
            enforced=enforced,
            mapping_id=mapping.id if mapping else None,
            manager=_person(manager),
            territory=_terr_ref(territory),
            parent_territory=_terr_ref(parent),
            is_live_trackable=bool(mapping and mapping.is_live_trackable),
            geofence_enabled=bool(mapping and mapping.geofence_enabled),
        )

    # ------------------------------------------------------------------ validation helpers
    def _edges(self, exclude_employee: int | None = None) -> dict[int, int]:
        """territory -> parent, from every active mapping that declares a parent."""
        query = self.db.query(Mapping.territory_id, Mapping.parent_territory_id).filter(
            Mapping.is_active == True,  # noqa: E712
            Mapping.parent_territory_id.isnot(None),
        )
        if exclude_employee is not None:
            query = query.filter(Mapping.employee_id != exclude_employee)
        return dict(query.all())

    @staticmethod
    def _within(node: int, ancestor: int, edges: dict[int, int]) -> bool:
        seen: set[int] = set()
        while node is not None and node not in seen:
            if node == ancestor:
                return True
            seen.add(node)
            node = edges.get(node)  # type: ignore[assignment]
        return False

    @staticmethod
    def _root(node: int, edges: dict[int, int]) -> int:
        seen: set[int] = set()
        while node in edges and node not in seen:
            seen.add(node)
            node = edges[node]
        return node

    def _reports_to(self, start_manager: int, target: int) -> bool:
        """True if ``target`` appears anywhere above ``start_manager`` (or is it) in the reporting chain."""
        seen: set[int] = set()
        cur: int | None = start_manager
        while cur is not None and cur not in seen:
            if cur == target:
                return True
            seen.add(cur)
            link = self._active_link(cur)
            cur = link.manager_id if link else None
        return False

    def _validate(self, data: MappingInput, employee: User) -> tuple[User | None, int | None]:
        """Run every business rule. Returns (manager, effective parent territory id)."""
        role = _role(employee)
        if role not in FIELD_ROLES:
            raise _bad("Only MR and Manager employees can be mapped to a territory.")
        if not employee.is_active or employee.is_deleted:
            raise _bad("This employee account is inactive.")

        territory = self._territory(data.territory_id)
        if territory is None or territory.is_deleted or not territory.is_active:
            raise _bad("The selected territory does not exist or is inactive.")
        for label, tid in (("parent", data.parent_territory_id), ("reference", data.ref_territory_id)):
            if tid is not None:
                other = self._territory(tid)
                if other is None or other.is_deleted or not other.is_active:
                    raise _bad(f"The selected {label} territory does not exist or is inactive.")
        if data.designation_id is not None:
            des = self.db.get(Designation, data.designation_id)
            if des is None or des.is_deleted or not des.is_active:
                raise _bad("The selected designation does not exist or is inactive.")

        manager: User | None = None
        manager_territory: int | None = None
        own_des = self.db.get(Designation, data.designation_id) if data.designation_id is not None else None
        if role == "MR":
            if data.manager_id is None:
                raise _bad("An MR must be assigned to a Manager.")
            manager = self._usable_user(data.manager_id)
            if manager is None or _role(manager) != "MANAGER":
                raise _bad("The selected manager does not exist, is inactive, or is not a Manager.")
            m_map = self._active_mapping(manager.id)
            if m_map is None:
                raise _bad("The selected manager has no active territory yet; assign the manager first.")
            manager_territory = m_map.territory_id
        elif data.manager_id is not None:
            # A manager may report to a strictly more senior manager (MD > DIRECTOR > RBH > ZBM > DBH > BH > ARBH).
            manager = self._usable_user(data.manager_id)
            if manager is None or _role(manager) != "MANAGER":
                raise _bad("The selected reporting manager does not exist, is inactive, or is not a Manager.")
            if manager.id == employee.id:
                raise _bad("An employee cannot report to themselves.", "CIRCULAR_HIERARCHY")
            m_map = self._active_mapping(manager.id)
            m_des = self.db.get(Designation, m_map.designation_id) if m_map and m_map.designation_id else None
            mine, theirs = rank_of(own_des.name if own_des else None), rank_of(m_des.name if m_des else None)
            if mine is None or theirs is None:
                raise _bad("Both employees need a designation before a manager can report to another manager.")
            if theirs >= mine:
                raise _bad(
                    "A manager must report to a more senior designation "
                    f"({m_des.name} cannot be above {own_des.name}).",  # type: ignore[union-attr]
                    "DESIGNATION_ORDER",
                )
            if self._reports_to(manager.id, employee.id):
                raise _bad("This reporting line would be circular.", "CIRCULAR_HIERARCHY")

        parent_id = data.parent_territory_id
        if parent_id == data.territory_id:
            raise _bad("A territory cannot be its own parent.", "CIRCULAR_HIERARCHY")

        edges = self._edges(exclude_employee=employee.id)
        existing_parent = edges.get(data.territory_id)
        if manager_territory is not None and parent_id is None and data.territory_id != manager_territory:
            # an MR territory sits under its existing parent, else under the manager's territory
            parent_id = existing_parent if existing_parent is not None else manager_territory
        if parent_id is not None:
            if existing_parent is not None and existing_parent != parent_id:
                raise _bad(
                    "This territory already sits under a different parent territory.", "PARENT_CONFLICT", 409
                )
            if self._within(parent_id, data.territory_id, edges):
                raise _bad("This parent would create a circular territory hierarchy.", "CIRCULAR_HIERARCHY")
            edges = {**edges, data.territory_id: parent_id}
        if (
            manager_territory is not None
            and not self._within(data.territory_id, manager_territory, edges)
            and self._root(data.territory_id, edges) != self._root(manager_territory, edges)
        ):
            raise _bad(
                "The territory is outside the selected manager's territory scope (it must sit in the same "
                "territory tree).", "OUTSIDE_MANAGER_SCOPE"
            )
        return manager, parent_id

    # ------------------------------------------------------------------ writes
    def _open(self, data: MappingInput, employee: User, manager: User | None, parent_id: int | None, actor: User) -> Mapping:
        now = _now()
        row = Mapping(
            employee_id=employee.id,
            territory_id=data.territory_id,
            parent_territory_id=parent_id,
            ref_territory_id=data.ref_territory_id,
            manager_id=manager.id if manager else None,
            designation_id=data.designation_id,
            ref_code=(data.ref_code or "").strip() or None,
            location_enabled=data.location_enabled,
            is_live_trackable=data.is_live_trackable,
            geofence_enabled=data.geofence_enabled,
            effective_from=data.effective_from,
            assigned_at=now,
            is_active=True,
            created_by=actor.id,
            updated_by=actor.id,
        )
        self.db.add(row)
        self._sync_manager_link(employee, manager, actor, now)
        profile = employee.employee_profile
        if profile is not None and profile.designation_status == "PROPOSED" and actor.id != employee.id:
            profile.designation_status = "VERIFIED"  # an Admin/Manager reviewed and saved this placement
        return row

    def _sync_manager_link(self, employee: User, manager: User | None, actor: User, now: datetime) -> None:
        """Keep ``manager_mr_assignments`` (read by team scoping) in step with the mapping."""
        if _role(employee) not in FIELD_ROLES:
            return
        link = self._active_link(employee.id)
        if link is not None and manager is not None and link.manager_id == manager.id:
            return
        if link is not None:
            link.is_active = False
            link.unassigned_at = now
            link.updated_by = actor.id
        if manager is not None:
            self.db.add(
                ManagerMRAssignment(
                    manager_id=manager.id, mr_id=employee.id, assigned_at=now, created_by=actor.id, updated_by=actor.id
                )
            )

    def _close(self, row: Mapping, actor: User, now: datetime) -> None:
        row.is_active = False
        row.unassigned_at = now
        row.updated_by = actor.id

    def create(self, data: MappingInput, actor: User) -> MappingResponse:
        employee = self.db.get(User, data.employee_id)
        if employee is None or employee.is_deleted:
            raise AppException("Employee not found.", code="NOT_FOUND", status_code=404)
        if self._active_mapping(employee.id) is not None:
            raise AppException(
                "This employee already has an active mapping. Change it instead of adding another.",
                code="DUPLICATE_ACTIVE_MAPPING",
                status_code=409,
            )
        manager, parent_id = self._validate(data, employee)
        row = self._open(data, employee, manager, parent_id, actor)
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    def change(self, mapping_id: int, data: MappingInput, actor: User) -> MappingResponse:
        """Reassign: closes the old row (history) and opens a new one for the same employee."""
        old = self._get(mapping_id)
        if not old.is_active:
            raise _bad("Only an active mapping can be changed; reactivate it first.", "MAPPING_NOT_ACTIVE", 409)
        if data.employee_id != old.employee_id:
            raise _bad("The employee of a mapping cannot be changed.")
        employee = self.db.get(User, old.employee_id)
        manager, parent_id = self._validate(data, employee)  # type: ignore[arg-type]
        self._close(old, actor, _now())
        self.db.flush()
        row = self._open(data, employee, manager, parent_id, actor)  # type: ignore[arg-type]
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    def deactivate(self, mapping_id: int, actor: User) -> MappingResponse:
        row = self._get(mapping_id)
        if not row.is_active:
            raise _bad("This mapping is already inactive.", "MAPPING_NOT_ACTIVE", 409)
        now = _now()
        self._close(row, actor, now)
        employee = self.db.get(User, row.employee_id)
        if employee is not None:
            self._sync_manager_link(employee, None, actor, now)  # an employee with no mapping is off the team
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    def reactivate(self, mapping_id: int, actor: User) -> MappingResponse:
        """Open a fresh row from a closed one (re-validated); the closed row stays as history."""
        old = self._get(mapping_id)
        if old.is_active:
            raise _bad("This mapping is already active.", "MAPPING_ACTIVE", 409)
        if self._active_mapping(old.employee_id) is not None:
            raise AppException(
                "This employee already has an active mapping.", code="DUPLICATE_ACTIVE_MAPPING", status_code=409
            )
        employee = self.db.get(User, old.employee_id)
        data = MappingInput(
            employee_id=old.employee_id,
            territory_id=old.territory_id,
            manager_id=old.manager_id,
            parent_territory_id=old.parent_territory_id,
            ref_territory_id=old.ref_territory_id,
            designation_id=old.designation_id,
            ref_code=old.ref_code,
            location_enabled=old.location_enabled,
            is_live_trackable=old.is_live_trackable,
            geofence_enabled=old.geofence_enabled,
            effective_from=None,
        )
        manager, parent_id = self._validate(data, employee)  # type: ignore[arg-type]
        row = self._open(data, employee, manager, parent_id, actor)  # type: ignore[arg-type]
        self.db.commit()
        self.db.refresh(row)
        return self._to_response(row)

    # ------------------------------------------------------------------ reads
    def _get(self, mapping_id: int) -> Mapping:
        row = self.db.get(Mapping, mapping_id)
        if row is None:
            raise AppException("Mapping not found.", code="NOT_FOUND", status_code=404)
        return row

    def get(self, mapping_id: int, viewer: User) -> MappingResponse:
        row = self._get(mapping_id)
        self._assert_can_view(viewer, row.employee_id)
        return self._to_response(row)

    def _team_ids(self, viewer: User) -> set[int] | None:
        """``None`` = everyone (admin); managers get themselves plus their active team."""
        role = _role(viewer)
        if role in ADMIN_CODES:
            return None
        if role == "MANAGER":
            team = {
                r[0]
                for r in self.db.query(ManagerMRAssignment.mr_id).filter(
                    ManagerMRAssignment.manager_id == viewer.id,
                    ManagerMRAssignment.is_active == True,  # noqa: E712
                    ManagerMRAssignment.unassigned_at.is_(None),
                )
            }
            return {viewer.id, *team}
        raise AppException("You do not have access to the territory hierarchy.", code="FORBIDDEN", status_code=403)

    def _assert_can_view(self, viewer: User, employee_id: int) -> None:
        allowed = self._team_ids(viewer)
        if allowed is not None and employee_id not in allowed:
            raise AppException("That employee is outside your team.", code="FORBIDDEN", status_code=403)

    def _to_response(self, row: Mapping, statuses: dict[int, AssignmentStatus] | None = None) -> MappingResponse:
        employee = self.db.get(User, row.employee_id)
        des = self.db.get(Designation, row.designation_id) if row.designation_id else None
        if row.is_active:
            if employee is None:
                status = "PENDING"
            elif statuses is not None and employee.id in statuses:
                status = statuses[employee.id].status
            else:
                status = self.status_for(employee).status
        else:
            status = "CLOSED"
        return MappingResponse(
            id=row.id,
            employee=_person(employee),  # type: ignore[arg-type]
            territory=_terr_ref(self._territory(row.territory_id)),  # type: ignore[arg-type]
            parent_territory=_terr_ref(self._territory(row.parent_territory_id)),
            ref_territory=_terr_ref(self._territory(row.ref_territory_id)),
            manager=_person(self.db.get(User, row.manager_id)) if row.manager_id else None,
            designation_id=row.designation_id,
            designation=des.name if des else None,
            ref_code=row.ref_code,
            location_enabled=row.location_enabled,
            is_live_trackable=row.is_live_trackable,
            geofence_enabled=row.geofence_enabled,
            effective_from=row.effective_from,
            assigned_at=row.assigned_at,
            unassigned_at=row.unassigned_at,
            is_active=row.is_active,
            status=status,
        )

    def list_mappings(
        self,
        viewer: User,
        search: str | None = None,
        status: str = "active",
        employee_id: int | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> MappingPage:
        allowed = self._team_ids(viewer)
        query = self.db.query(Mapping).join(User, User.id == Mapping.employee_id).join(
            TerritoryMaster, TerritoryMaster.id == Mapping.territory_id
        )
        if allowed is not None:
            query = query.filter(Mapping.employee_id.in_(allowed))
        if employee_id is not None:
            query = query.filter(Mapping.employee_id == employee_id)
        if status == "active":
            query = query.filter(Mapping.is_active == True)  # noqa: E712
        elif status == "inactive":
            query = query.filter(Mapping.is_active == False)  # noqa: E712
        if search and search.strip():
            like = f"%{search.strip()}%"
            query = query.filter(
                or_(
                    User.full_name.ilike(like),
                    User.registration_code.ilike(like),
                    TerritoryMaster.name.ilike(like),
                    TerritoryMaster.code.ilike(like),
                )
            )
        total = query.count()
        rows = (
            query.order_by(Mapping.is_active.desc(), Mapping.assigned_at.desc(), Mapping.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        # Pre-load everything the rows reference (one query per table, not per row); the
        # ``db.get`` calls in ``_to_response`` then hit the identity map.
        held_users = self._load_many(
            User, {r.employee_id for r in rows} | {r.manager_id for r in rows if r.manager_id}
        )
        held_des = self._load_many(Designation, {r.designation_id for r in rows if r.designation_id})
        held_terr = self._load_many(
            TerritoryMaster,
            {t for r in rows for t in (r.territory_id, r.parent_territory_id, r.ref_territory_id) if t},
        )
        employees = [u for u in (self.db.get(User, r.employee_id) for r in rows if r.is_active) if u is not None]
        statuses = self._statuses(list({u.id: u for u in employees}.values()))
        items = [self._to_response(r, statuses) for r in rows]
        del held_users, held_des, held_terr
        return MappingPage(
            items=items,
            total=total,
            page=page,
            page_size=page_size,
            pages=(total + page_size - 1) // page_size,
        )

    def pending(self, viewer: User) -> list[PendingEmployee]:
        allowed = self._team_ids(viewer)
        query = self.db.query(User).filter(User.is_active == True, User.is_deleted == False)  # noqa: E712
        out: list[PendingEmployee] = []
        candidates = [
            u
            for u in query.order_by(User.full_name).all()
            if _role(u) in FIELD_ROLES and (allowed is None or u.id in allowed)
        ]
        statuses = self._statuses(candidates)
        for user in candidates:
            st = statuses[user.id]
            if st.status == "PENDING":
                out.append(
                    PendingEmployee(
                        user_id=user.id,
                        name=user.full_name,
                        reg_code=user.registration_code,
                        role=_role(user),
                        reasons=st.reasons,
                        manager=st.manager,
                        territory=st.territory,
                    )
                )
        return out

    def tree(
        self, viewer: User, status: str = "all", search: str | None = None, territory_id: int | None = None
    ) -> TreeResponse:
        """Company -> reporting chain (MD ... MR), built only from stored manager links."""
        from app.modules.company_profile.models import CompanyProfile

        allowed = self._team_ids(viewer)
        users = [
            u
            for u in self.db.query(User).filter(User.is_active == True, User.is_deleted == False).all()  # noqa: E712
            if _role(u) in FIELD_ROLES and (allowed is None or u.id in allowed)
        ]
        by_id = {u.id: u for u in users}
        links = dict(self.db.query(ManagerMRAssignment.mr_id, ManagerMRAssignment.manager_id).filter(
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            ))
        maps = {m.employee_id: m for m in self.db.query(Mapping).filter(Mapping.is_active == True)}  # noqa: E712
        terr = {t.id: t for t in self.db.query(TerritoryMaster).all()}
        des = {d.id: d.name for d in self.db.query(Designation).all()}
        edges = self._edges()
        needle = (search or "").strip().lower()
        statuses = self._statuses(users)

        def node(u: User) -> TreeNode:
            st = statuses[u.id]
            m = maps.get(u.id)
            t = terr.get(m.territory_id) if m else None
            p = terr.get(m.parent_territory_id) if m and m.parent_territory_id else None
            hay = " ".join(
                x.lower() for x in (u.full_name, u.registration_code or "", t.name if t else "", t.code if t else "")
            )
            return TreeNode(
                key=f"u{u.id}",
                kind="EMPLOYEE",
                user_id=u.id,
                name=u.full_name,
                reg_code=u.registration_code,
                role=_role(u),
                designation=des.get(m.designation_id) if m and m.designation_id else None,
                territory=_terr_ref(t),
                parent_territory=_terr_ref(p),
                status=st.status,
                reasons=st.reasons,
                is_match=bool(needle) and needle in hay,
            )

        def wanted(n: TreeNode) -> bool:
            if status == "active" and n.status != "ACTIVE":
                return False
            if status == "inactive" and n.status == "ACTIVE":
                return False
            if territory_id is not None:
                m = maps.get(n.user_id or 0)
                if not m or not self._within(m.territory_id, territory_id, edges):
                    return False
            return True

        kids: dict[int, list[User]] = {}
        roots: list[User] = []
        for u in users:
            parent = links.get(u.id)
            if parent in by_id and parent != u.id:
                kids.setdefault(parent, []).append(u)
            elif _role(u) == "MANAGER":
                roots.append(u)  # a top-of-line manager (MD, or one whose own manager is outside this view)

        def build(u: User, force: bool, trail: frozenset[int]) -> TreeNode | None:
            n = node(u)
            sub = [
                c
                for c in (
                    build(k, force or n.is_match, trail | {u.id})
                    for k in sorted(kids.get(u.id, []), key=lambda x: x.full_name)
                    if k.id not in trail
                )
                if c is not None
            ]
            n.children = sub
            visible = wanted(n) and (not needle or n.is_match or force)
            return n if visible or sub else None

        company = self.db.query(CompanyProfile).first()
        root = TreeNode(key="company", kind="COMPANY", name=(company.company_name if company else "Company"))
        for mgr in sorted(roots, key=lambda x: x.full_name):
            built = build(mgr, False, frozenset())
            if built is not None:
                root.children.append(built)

        shown = active = pending = matched = 0
        stack = list(root.children)
        while stack:
            x = stack.pop()
            shown += 1
            active += x.status == "ACTIVE"
            pending += x.status != "ACTIVE"
            matched += x.is_match
            stack.extend(x.children)
        return TreeResponse(total=shown, active=active, pending=pending, root=root, matched=matched)


# ---------------------------------------------------------------------- field-work guard
def require_territory_assignment(
    current_user: User = Depends(get_current_user), db: Session = Depends(get_db)
) -> User:
    """Dependency for field-work endpoints: blocks Managers/MRs with no active assignment (when enforced)."""
    if _role(current_user) in ADMIN_CODES:
        return current_user
    if not enforcement_enabled(db):
        return current_user
    if HierarchyService(db).status_for(current_user).status != "ACTIVE":
        raise AppException(PENDING_MESSAGE, code="TERRITORY_ASSIGNMENT_REQUIRED", status_code=403)
    return current_user
