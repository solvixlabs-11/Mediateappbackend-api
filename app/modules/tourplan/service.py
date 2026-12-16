"""Monthly Tour Plan v2: plans, area requests, change requests, history and the access rules around them.

Who does what
* MR and Manager each create and submit their OWN monthly plan.
* An MR's plan is decided by the MR's CURRENT active Manager; a Manager's plan by Admin. Admin may also decide an
  MR's plan (override). Nobody decides their own.
* Admin can create / edit / submit a plan ON BEHALF of an MR or Manager (recorded in the history), return a plan for
  correction and reopen an approved / rejected / returned plan with a mandatory reason.
* New-area requests are decided by Admin only. An emergency change request of an MR is decided by the MR's current
  Manager (owner decision D3, 2026-12-14); Admin may also decide it, and decides a Manager's own requests.
* A working day may have several areas and several Working With people (``tp_entry_areas`` /
  ``tp_entry_working_with``, decision D2); the first of each is also kept on ``tp_plan_entries`` for older clients.
* An area is selectable only through an open row in ``employee_area_assignments`` (see ``active_assigned_area_ids``).
"""

from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date

from fastapi import HTTPException, status
from sqlalchemy import func, or_, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.timezone import ist_today
from app.core.visibility import ADMIN_CODES, active_team_mr_ids, is_active_team_member
from app.db.mixins import utc_now
from app.modules.audit.service import AuditService
from app.modules.customers.models import Chemist, Doctor, Stockist
from app.modules.dcr.models import DcrVisit
from app.modules.deviations.models import RouteDeviation
from app.modules.employee_areas.schemas import AreaAssignmentCreate
from app.modules.employee_areas.service import (
    EmployeeAreaService,
    active_assigned_area_ids,
    area_refs,
    usable_area,
)
from app.modules.masters.models import Area, City, District, State
from app.modules.tourplan import calendar_rules
from app.modules.tourplan.models import (
    MAX_AREAS_PER_DAY,
    MAX_WORKING_WITH_PER_DAY,
    TpAreaRequest,
    TpChangeRequest,
    TpEntryArea,
    TpEntryWorkingWith,
    TpHistory,
    TpMonthlyPlan,
    TpPlanEntry,
    TpVisitRejection,
)
from app.modules.tourplan.notify import TourPlanNotifier, active_admin_ids
from app.modules.tourplan.schemas import (
    AreaRequestCreate,
    AreaRequestDecision,
    AreaRequestOut,
    ChangeRequestCreate,
    ChangeRequestDecision,
    ChangeRequestOut,
    CutoffOverride,
    EntryAreaOut,
    EntryInput,
    EntryOut,
    HistoryOut,
    MyAreasOut,
    PlanHistoryList,
    PlanHistoryRow,
    PlanList,
    PlanOut,
    PlanSave,
    PlanSummary,
    PlanSummaryStats,
    PrefillOut,
    ReviewerOut,
    TourPlanPersonRef,
    VisitRejectionOut,
)
from app.modules.users.models import ManagerMRAssignment, Role, User

OWNER_ROLES = ("MR", "MANAGER")
EDITABLE = ("DRAFT", "REJECTED", "RETURNED")
ADMIN_EDITABLE = (*EDITABLE, "SUBMITTED")
REOPENABLE = ("APPROVED", "REJECTED", "RETURNED")
MONTHS = [calendar.month_name[i] for i in range(13)]

# One plan day as validated and stored: (date, day type, area ids, new-area request ids, Working With user ids)
Day = tuple[date, str, list[int], list[int], list[int]]


def _day_from_input(e: EntryInput) -> Day:
    return (e.work_date, e.day_type, e.all_area_ids(), e.all_request_ids(), e.all_working_with())


def _err(code: int, detail: str) -> HTTPException:
    return HTTPException(code, detail)


def _role(user: User | None) -> str:
    return user.role.code if user is not None and user.role else ""


def _is_admin(user: User) -> bool:
    return _role(user) in ADMIN_CODES


def _person(u: User | None) -> TourPlanPersonRef | None:
    if u is None:
        return None
    return TourPlanPersonRef(id=u.id, name=u.full_name, code=u.registration_code, role=_role(u))


def _label(year: int, month: int) -> str:
    return f"{MONTHS[month]} {year}"


class TourPlanService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.notifier = TourPlanNotifier(db)

    # ================================================================== shared helpers
    def _users(self, ids: set[int | None]) -> dict[int, User]:
        wanted = {i for i in ids if i is not None}
        if not wanted:
            return {}
        return {u.id: u for u in self.db.query(User).filter(User.id.in_(wanted))}

    def _require_owner(self, user: User) -> None:
        if _role(user) not in OWNER_ROLES:
            raise _err(status.HTTP_403_FORBIDDEN, "Only an MR or a Manager has a Tour Plan.")

    def active_manager(self, mr_id: int) -> User | None:
        """The MR's current Manager (open link, active, not deleted, really a Manager)."""
        link = (
            self.db.query(ManagerMRAssignment)
            .filter(
                ManagerMRAssignment.mr_id == mr_id,
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .first()
        )
        if link is None:
            return None
        manager = self.db.get(User, link.manager_id)
        if manager is None or not manager.is_active or manager.is_deleted or _role(manager) != "MANAGER":
            return None
        return manager

    @staticmethod
    def _check_month_open(year: int, month: int) -> None:
        today = ist_today()
        if (year, month) < (today.year, today.month):
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "A month that has already ended cannot be planned.")

    def _scope_ids(self, user: User) -> list[int] | None:
        """Employee ids whose plans this user may see; ``None`` = everyone (Admin)."""
        if _is_admin(user):
            return None
        if _role(user) == "MANAGER":
            return [user.id, *active_team_mr_ids(self.db, user.id)]
        return [user.id]

    def _can_view(self, user: User, plan: TpMonthlyPlan) -> bool:
        if _is_admin(user) or plan.employee_id == user.id:
            return True
        return _role(user) == "MANAGER" and plan.owner_role == "MR" and is_active_team_member(
            self.db, user.id, plan.employee_id
        )

    def _can_decide(self, user: User, plan: TpMonthlyPlan, team: set[int] | None = None) -> bool:
        if plan.status != "SUBMITTED" or plan.employee_id == user.id:
            return False
        if _is_admin(user):
            return True
        if _role(user) == "MANAGER" and plan.owner_role == "MR":
            if team is not None:
                return plan.employee_id in team
            return is_active_team_member(self.db, user.id, plan.employee_id)
        return False

    def _plan_for(self, user: User, plan_id: int) -> TpMonthlyPlan:
        plan = self.db.get(TpMonthlyPlan, plan_id)
        if plan is None or plan.is_deleted or not self._can_view(user, plan):
            raise _err(status.HTTP_404_NOT_FOUND, "Tour Plan not found")  # never reveal another team's plan exists
        return plan

    def _log(
        self, plan_id: int, action: str, actor: User, *, from_status: str | None = None, to_status: str | None = None,
        remarks: str | None = None, entry_id: int | None = None, area_request_id: int | None = None,
        change_request_id: int | None = None, detail: dict | None = None,
    ) -> None:
        self.db.add(TpHistory(
            plan_id=plan_id, entry_id=entry_id, area_request_id=area_request_id, change_request_id=change_request_id,
            action=action, from_status=from_status, to_status=to_status, actor_id=actor.id, occurred_at=utc_now(),
            remarks=remarks, detail_json=json.dumps(detail, default=str) if detail else None, created_by=actor.id,
        ))

    def _get_or_create_plan(self, user: User, year: int, month: int, actor: User | None = None) -> TpMonthlyPlan:
        actor = actor or user
        plan = (
            self.db.query(TpMonthlyPlan)
            .filter(
                TpMonthlyPlan.employee_id == user.id, TpMonthlyPlan.plan_year == year,
                TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if plan is not None:
            return plan
        plan = TpMonthlyPlan(
            employee_id=user.id, owner_role=_role(user), plan_year=year, plan_month=month, status="DRAFT",
            created_by=actor.id,
        )
        self.db.add(plan)
        try:
            self.db.flush()
        except IntegrityError:  # a parallel request created it first: use that one
            self.db.rollback()
            plan = (
                self.db.query(TpMonthlyPlan)
                .filter(TpMonthlyPlan.employee_id == user.id, TpMonthlyPlan.plan_year == year,
                        TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False)  # noqa: E712
                .one()
            )
            return plan
        self._log(plan.id, "CREATED", actor, to_status="DRAFT",
                  detail={"on_behalf_of": user.id} if actor.id != user.id else None)
        return plan

    def _transition(self, plan: TpMonthlyPlan, from_statuses: tuple[str, ...], **values) -> bool:
        """Compare-and-set the plan status so two parallel requests cannot both succeed."""
        values["row_version"] = TpMonthlyPlan.row_version + 1
        changed = (
            self.db.query(TpMonthlyPlan)
            .filter(TpMonthlyPlan.id == plan.id, TpMonthlyPlan.status.in_(from_statuses))
            .update(values, synchronize_session=False)
        )
        self.db.expire(plan)
        return changed == 1

    # ================================================================== a day's areas and Working With people
    def _children(self, entry_ids: list[int]) -> tuple[dict[int, list[TpEntryArea]], dict[int, list[int]]]:
        areas: dict[int, list[TpEntryArea]] = defaultdict(list)
        people: dict[int, list[int]] = defaultdict(list)
        if entry_ids:
            for a in (self.db.query(TpEntryArea).filter(TpEntryArea.entry_id.in_(entry_ids))
                      .order_by(TpEntryArea.sort_order, TpEntryArea.id)):
                areas[a.entry_id].append(a)
            for w in (self.db.query(TpEntryWorkingWith).filter(TpEntryWorkingWith.entry_id.in_(entry_ids))
                      .order_by(TpEntryWorkingWith.sort_order, TpEntryWorkingWith.id)):
                people[w.entry_id].append(w.user_id)
        return areas, people

    @staticmethod
    def _day_of(entry: TpPlanEntry, areas: dict[int, list[TpEntryArea]], people: dict[int, list[int]]) -> Day:
        """The stored day. Rows written before the child tables existed fall back to the entry's single fields."""
        rows = areas.get(entry.id)
        if rows:
            area_ids = [r.area_id for r in rows if r.area_id]
            request_ids = [r.area_request_id for r in rows if r.area_request_id]
        else:
            area_ids = [entry.area_id] if entry.area_id else []
            request_ids = [entry.area_request_id] if entry.area_request_id and not entry.area_id else []
        with_ids = people.get(entry.id) or ([entry.working_with_user_id] if entry.working_with_user_id else [])
        return (entry.work_date, entry.day_type, area_ids, request_ids, with_ids)

    def _stored_days(self, entries: list[TpPlanEntry]) -> list[Day]:
        areas, people = self._children([e.id for e in entries])
        return [self._day_of(e, areas, people) for e in entries]

    def _write_day(self, row: TpPlanEntry, day: Day, actor_id: int) -> None:
        """Store a day on the entry (first area / person) and in the child tables (all of them)."""
        _, day_type, area_ids, request_ids, with_ids = day
        working = day_type == "WORKING"
        area_ids, request_ids, with_ids = (area_ids, request_ids, with_ids) if working else ([], [], [])
        row.day_type = day_type
        row.area_id = area_ids[0] if area_ids else None
        row.area_request_id = request_ids[0] if request_ids and not area_ids else None
        row.working_with_user_id = with_ids[0] if with_ids else None
        self.db.flush()  # a new entry gets its id here
        self.db.query(TpEntryArea).filter(TpEntryArea.entry_id == row.id).delete(synchronize_session=False)
        self.db.query(TpEntryWorkingWith).filter(TpEntryWorkingWith.entry_id == row.id).delete(synchronize_session=False)
        self.db.flush()
        order = 0
        for area_id in area_ids:
            self.db.add(TpEntryArea(entry_id=row.id, area_id=area_id, sort_order=order, created_by=actor_id))
            order += 1
        for request_id in request_ids:
            self.db.add(TpEntryArea(entry_id=row.id, area_request_id=request_id, sort_order=order, created_by=actor_id))
            order += 1
        for i, user_id in enumerate(with_ids):
            self.db.add(TpEntryWorkingWith(entry_id=row.id, user_id=user_id, sort_order=i, created_by=actor_id))

    def _effective_areas(self, entry: TpPlanEntry) -> list[int]:
        """Master areas the day really authorises: assigned areas plus areas of APPROVED new-area requests."""
        areas, people = self._children([entry.id])
        _, _, area_ids, request_ids, _ = self._day_of(entry, areas, people)
        out = list(area_ids)
        for req in self.db.query(TpAreaRequest).filter(TpAreaRequest.id.in_(request_ids or [0])):
            if req.status == "APPROVED" and req.area_id and req.area_id not in out:
                out.append(req.area_id)
        return out

    def working_with_options(self, owner_role: str, owner_id: int) -> list[int]:
        """MR: their current Manager and the other MRs of that Manager's team. Manager: their own team's MRs."""
        if owner_role == "MR":
            manager = self.active_manager(owner_id)
            if manager is None:
                return []
            return [manager.id, *[i for i in active_team_mr_ids(self.db, manager.id) if i != owner_id]]
        if owner_role == "MANAGER":
            return list(active_team_mr_ids(self.db, owner_id))
        return []

    def _cutoff_fields(self, plan: TpMonthlyPlan | None, owner: User, year: int, month: int, viewer: User) -> dict:
        deadline = calendar_rules.submission_deadline(self.db, year, month)
        passed = calendar_rules.cutoff_passed(self.db, year, month)
        override = plan is not None and plan.cutoff_override_at is not None
        return {
            "submission_deadline": deadline, "cutoff_passed": passed, "cutoff_override": override,
            "cutoff_override_reason": plan.cutoff_override_reason if override else None,
            "can_override_cutoff": _is_admin(viewer) and passed and not override and _role(owner) in OWNER_ROLES
            and (plan is None or plan.status in EDITABLE),
        }

    # ================================================================== lookups for the UI
    def my_areas(self, user: User, employee_id: int | None) -> MyAreasOut:
        target = user
        if employee_id is not None and employee_id != user.id:
            if not _is_admin(user):
                raise _err(status.HTTP_403_FORBIDDEN, "You can only see your own assigned areas.")
            target = self.db.get(User, employee_id)
            if target is None or target.is_deleted:
                raise _err(status.HTTP_404_NOT_FOUND, "Employee not found")
        refs = area_refs(self.db, active_assigned_area_ids(self.db, target.id))
        areas = sorted(refs.values(), key=lambda a: (a.state, a.district or "", a.city, a.name))
        return MyAreasOut(employee=_person(target), areas=areas)

    def reviewer(self, user: User) -> ReviewerOut:
        if _is_admin(user):
            return ReviewerOut(required=False, message="Admin does not submit a Tour Plan.")
        self._require_owner(user)
        if _role(user) == "MANAGER":
            return ReviewerOut(required=False, message="Your Tour Plan is approved by Admin.")
        manager = self.active_manager(user.id)
        if manager is None:
            return ReviewerOut(required=True, manager=None,
                               message="No Manager is assigned to you. Please contact your Admin.")
        return ReviewerOut(required=True, manager=_person(manager))

    # ================================================================== building responses
    def _geo_names(self, reqs: list[TpAreaRequest]) -> tuple[dict[int, str], dict[int, str], dict[int, str]]:
        def names(model, ids: set[int | None]) -> dict[int, str]:
            wanted = {i for i in ids if i is not None}
            if not wanted:
                return {}
            return {r.id: r.name.strip() for r in self.db.query(model).filter(model.id.in_(wanted))}

        return (
            names(State, {r.state_id for r in reqs}),
            names(District, {r.district_id for r in reqs}),
            names(City, {r.city_id for r in reqs}),
        )

    def _area_requests_out(self, reqs: list[TpAreaRequest]) -> list[AreaRequestOut]:
        if not reqs:
            return []
        users = self._users({r.employee_id for r in reqs} | {r.manager_id for r in reqs} | {r.decided_by for r in reqs})
        matches = self._pending_matches(reqs)  # added to the master after the request was made
        refs = area_refs(self.db, {r.area_id for r in reqs} | set(matches.values()))
        states, districts, cities = self._geo_names(reqs)
        plans = {p.id: p for p in self.db.query(TpMonthlyPlan).filter(TpMonthlyPlan.id.in_({r.plan_id for r in reqs}))}
        held: dict[int, set[int]] = {}
        out = []
        for r in reqs:
            if r.employee_id not in held:
                held[r.employee_id] = active_assigned_area_ids(self.db, r.employee_id)
            plan = plans.get(r.plan_id)
            area_id = r.area_id or matches.get(r.id)
            out.append(AreaRequestOut(
                id=r.id, plan_id=r.plan_id, employee=_person(users.get(r.employee_id)),
                manager=_person(users.get(r.manager_id)), planned_date=r.planned_date,
                plan_year=plan.plan_year if plan else None, plan_month=plan.plan_month if plan else None,
                area=refs.get(area_id) if area_id else None, state_id=r.state_id, state=states.get(r.state_id),
                district_id=r.district_id, district=districts.get(r.district_id) if r.district_id else None,
                city_id=r.city_id, city=cities.get(r.city_id) if r.city_id else None,
                requested_area_name=r.requested_area_name, reason=r.reason, status=r.status,
                created_at=r.created_at, decided_by=_person(users.get(r.decided_by)), decided_at=r.decided_at,
                decision_remarks=r.decision_remarks, resolved_assignment_id=r.resolved_assignment_id,
                employee_has_area=bool(area_id and area_id in held[r.employee_id]),
            ))
        return out

    def _summary(self, plan: TpMonthlyPlan, users: dict[int, User], counts: dict[int, tuple[int, ...]],
                 viewer: User, team: set[int] | None) -> PlanSummary:
        entries, working, pending, weekly, holidays, leaves, meetings = counts.get(plan.id, (0, 0, 0, 0, 0, 0, 0))
        decidable = self._can_decide(viewer, plan, team)
        return PlanSummary(
            id=plan.id, employee=_person(users.get(plan.employee_id)), owner_role=plan.owner_role,
            year=plan.plan_year, month=plan.plan_month, status=plan.status,
            reviewer=_person(users.get(plan.reviewer_manager_id)), submitted_at=plan.submitted_at,
            decided_at=plan.decided_at, decided_by=_person(users.get(plan.decided_by)),
            decision_remarks=plan.decision_remarks, submission_count=plan.submission_count,
            entry_count=entries, working_days=working, pending_area_requests=pending,
            weekly_offs=weekly, holidays=holidays, leaves=leaves, meetings=meetings,
            can_decide=decidable, can_return=decidable,
            can_reopen=_is_admin(viewer) and plan.status in REOPENABLE,
            can_admin_edit=_is_admin(viewer) and plan.status in ADMIN_EDITABLE,
            created_by=_person(users.get(plan.created_by)), updated_by=_person(users.get(plan.updated_by)),
            updated_at=plan.updated_at,
        )

    def _counts(self, plan_ids: list[int]) -> dict[int, tuple[int, ...]]:
        """(entries, working, pending area requests, weekly offs, holidays, leaves, meetings) per plan."""
        if not plan_ids:
            return {}
        by_type: dict[int, dict[str, int]] = defaultdict(dict)
        for pid, day_type, n in (
            self.db.query(TpPlanEntry.plan_id, TpPlanEntry.day_type, func.count(TpPlanEntry.id))
            .filter(TpPlanEntry.plan_id.in_(plan_ids))
            .group_by(TpPlanEntry.plan_id, TpPlanEntry.day_type)
        ):
            by_type[pid][day_type] = n
        pending = dict(
            self.db.query(TpAreaRequest.plan_id, func.count(TpAreaRequest.id))
            .filter(TpAreaRequest.plan_id.in_(plan_ids), TpAreaRequest.status == "PENDING")
            .group_by(TpAreaRequest.plan_id).all()
        )
        out = {}
        for pid in plan_ids:
            t = by_type.get(pid, {})
            out[pid] = (sum(t.values()), t.get("WORKING", 0), pending.get(pid, 0), t.get("WEEKLY_OFF", 0),
                        t.get("HOLIDAY", 0), t.get("LEAVE", 0), t.get("MEETING", 0))
        return out

    def _plan_out(self, plan: TpMonthlyPlan, viewer: User) -> PlanOut:
        entries = (
            self.db.query(TpPlanEntry).filter(TpPlanEntry.plan_id == plan.id).order_by(TpPlanEntry.work_date).all()
        )
        child_areas, child_people = self._children([e.id for e in entries])
        days = {e.id: self._day_of(e, child_areas, child_people) for e in entries}
        reqs = self.db.query(TpAreaRequest).filter(TpAreaRequest.plan_id == plan.id).order_by(TpAreaRequest.id).all()
        req_by_id = {r.id: r for r in reqs}
        options = self.working_with_options(plan.owner_role, plan.employee_id)
        users = self._users({plan.employee_id, plan.reviewer_manager_id, plan.decided_by, plan.created_by,
                             plan.updated_by, *options} | {u for d in days.values() for u in d[4]})
        pending_changes = {
            c.entry_id: c.id
            for c in self.db.query(TpChangeRequest).filter(
                TpChangeRequest.entry_id.in_([e.id for e in entries] or [0]), TpChangeRequest.status == "PENDING")
        }
        deviations = dict(
            self.db.query(RouteDeviation.plan_entry_id, func.count(RouteDeviation.id))
            .filter(RouteDeviation.plan_entry_id.in_([e.id for e in entries] or [0]),
                    RouteDeviation.status.in_(("SUBMITTED", "APPROVED")), RouteDeviation.is_deleted == False)  # noqa: E712
            .group_by(RouteDeviation.plan_entry_id).all()
        )
        refs = area_refs(self.db, {a for d in days.values() for a in d[2]} | {r.area_id for r in reqs})

        def area_out(area_id: int | None, request_id: int | None) -> EntryAreaOut:
            if area_id:
                return EntryAreaOut(area=refs.get(area_id), area_kind="ASSIGNED")
            req = req_by_id.get(request_id)
            return EntryAreaOut(
                area=refs.get(req.area_id) if req and req.area_id else None,
                area_kind=f"REQUEST_{req.status}" if req else None, area_request_id=request_id,
                area_request_status=req.status if req else None,
                requested_area_name=req.requested_area_name if req else None,
            )

        entry_out: list[EntryOut] = []
        for e in entries:
            _, _, area_ids, request_ids, with_ids = days[e.id]
            areas = [area_out(a, None) for a in area_ids] + [area_out(None, r) for r in request_ids]
            first = areas[0] if areas else EntryAreaOut()
            people = [_person(users.get(u)) for u in with_ids if users.get(u)]
            entry_out.append(EntryOut(
                id=e.id, work_date=e.work_date, day_type=e.day_type, area=first.area, area_kind=first.area_kind,
                area_request_id=first.area_request_id, area_request_status=first.area_request_status,
                requested_area_name=first.requested_area_name, working_with=people[0] if people else None,
                areas=areas, working_with_people=people, remarks=e.remarks,
                pending_change_request_id=pending_changes.get(e.id), deviations=deviations.get(e.id, 0),
            ))
        team = set(active_team_mr_ids(self.db, viewer.id)) if _role(viewer) == "MANAGER" else None
        kinds = [e.day_type for e in entries]
        base = self._summary(plan, users, {plan.id: (
            len(entries), kinds.count("WORKING"), sum(r.status == "PENDING" for r in reqs), kinds.count("WEEKLY_OFF"),
            kinds.count("HOLIDAY"), kinds.count("LEAVE"), kinds.count("MEETING"))}, viewer, team)
        owner = users.get(plan.employee_id) or self.db.get(User, plan.employee_id)
        return PlanOut(
            **base.model_dump(), entries=entry_out, area_requests=self._area_requests_out(reqs),
            can_edit=plan.employee_id == viewer.id and plan.status in EDITABLE, row_version=plan.row_version,
            working_with_options=[_person(users[u]) for u in options if u in users],
            **self._cutoff_fields(plan, owner, plan.plan_year, plan.plan_month, viewer),
        )

    def _empty_plan(self, user: User, year: int, month: int, viewer: User | None = None) -> PlanOut:
        manager = self.active_manager(user.id) if _role(user) == "MR" else None
        options = self.working_with_options(_role(user), user.id)
        people = self._users(set(options))
        return PlanOut(
            id=None, employee=_person(user), owner_role=_role(user), year=year, month=month, status="NOT_CREATED",
            reviewer=_person(manager), can_edit=True,
            working_with_options=[_person(people[u]) for u in options if u in people],
            **self._cutoff_fields(None, user, year, month, viewer or user),
        )

    # ================================================================== MR / Manager: own plan
    def get_my_plan(self, user: User, year: int, month: int) -> PlanOut:
        if _is_admin(user):  # Admin has no plan of their own: a read-only empty shell (writes stay 403)
            shell = self._empty_plan(user, year, month)
            shell.can_edit = False
            return shell
        self._require_owner(user)
        plan = (
            self.db.query(TpMonthlyPlan)
            .filter(TpMonthlyPlan.employee_id == user.id, TpMonthlyPlan.plan_year == year,
                    TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False)  # noqa: E712
            .first()
        )
        return self._plan_out(plan, user) if plan else self._empty_plan(user, year, month)

    def _entry_problems(self, plan: TpMonthlyPlan, owner: User, days: list[Day], held: set[int],
                        options: list[int]) -> list[str]:
        problems: list[str] = []
        first = date(plan.plan_year, plan.plan_month, 1)
        last = date(plan.plan_year, plan.plan_month, calendar.monthrange(plan.plan_year, plan.plan_month)[1])
        seen: set[date] = set()
        allowed_with = set(options)
        for work_date, day_type, area_ids, request_ids, with_ids in days:
            tag = work_date.isoformat()
            if not first <= work_date <= last:
                problems.append(f"{tag}: the date is outside {_label(plan.plan_year, plan.plan_month)}")
                continue
            if work_date in seen:
                problems.append(f"{tag}: the date is listed more than once")
                continue
            seen.add(work_date)
            if day_type != "WORKING":
                if area_ids or request_ids or with_ids:
                    problems.append(f"{tag}: a {day_type.replace('_', ' ').lower()} cannot have an area or Working With")
                continue
            if not area_ids and not request_ids:
                problems.append(f"{tag}: choose at least one working area (assigned area or new-area request)")
            elif len(area_ids) + len(request_ids) > MAX_AREAS_PER_DAY:
                problems.append(f"{tag}: choose at most {MAX_AREAS_PER_DAY} areas for a day")
            if any(a not in held for a in area_ids):
                problems.append(f"{tag}: the selected area is not assigned to you")
            for request_id in request_ids:
                req = self.db.get(TpAreaRequest, request_id)
                if (req is None or req.plan_id != plan.id or req.employee_id != owner.id
                        or req.status not in ("PENDING", "APPROVED") or req.planned_date != work_date):
                    problems.append(f"{tag}: the new-area request is not valid for this date")
            if len(with_ids) > MAX_WORKING_WITH_PER_DAY:
                problems.append(f"{tag}: choose at most {MAX_WORKING_WITH_PER_DAY} Working With people")
            elif owner.id in with_ids:
                problems.append(f"{tag}: you cannot choose yourself as Working With")
            elif any(w not in allowed_with for w in with_ids):
                problems.append(
                    f"{tag}: Working With must be your own current Manager or a colleague in your Manager's team"
                    if plan.owner_role == "MR" else f"{tag}: Working With must be an MR in your own team"
                )
        return problems

    def _dates_with_history(self, entry_ids: list[int]) -> set[date]:
        """Dates whose entry is referenced by change requests or history rows (those keep their entry for good)."""
        if not entry_ids:
            return set()
        ids = {r[0] for r in self.db.query(TpChangeRequest.entry_id).filter(TpChangeRequest.entry_id.in_(entry_ids))}
        ids |= {r[0] for r in self.db.query(TpHistory.entry_id).filter(TpHistory.entry_id.in_(entry_ids))}
        if not ids:
            return set()
        return {r[0] for r in self.db.query(TpPlanEntry.work_date).filter(TpPlanEntry.id.in_(ids))}

    def save_my_plan(self, user: User, year: int, month: int, payload: PlanSave) -> PlanOut:
        self._require_owner(user)
        return self._save(user, user, year, month, payload)

    def _admin_target(self, admin: User, employee_id: int) -> User:
        if not _is_admin(admin):
            raise _err(status.HTTP_403_FORBIDDEN, "Only Admin can manage a plan on behalf of an employee.")
        owner = self.db.get(User, employee_id)
        if owner is None or owner.is_deleted or not owner.is_active:
            raise _err(status.HTTP_404_NOT_FOUND, "Employee not found")
        if _role(owner) not in OWNER_ROLES:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Only an MR or a Manager has a Tour Plan.")
        return owner

    def admin_get_plan(self, admin: User, employee_id: int, year: int, month: int) -> PlanOut:
        if not _is_admin(admin):
            raise _err(status.HTTP_403_FORBIDDEN, "Only Admin can manage a plan on behalf of an employee.")
        target = self.db.get(User, employee_id)
        if target is not None and not target.is_deleted and _role(target) not in OWNER_ROLES:
            shell = self._empty_plan(target, year, month)  # e.g. an Admin has no plan: a read-only empty shell
            shell.can_edit = False
            return shell
        owner = self._admin_target(admin, employee_id)
        plan = (
            self.db.query(TpMonthlyPlan)
            .filter(TpMonthlyPlan.employee_id == owner.id, TpMonthlyPlan.plan_year == year,
                    TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False)  # noqa: E712
            .first()
        )
        if plan:
            return self._plan_out(plan, admin)
        shell = self._empty_plan(owner, year, month, admin)
        shell.can_admin_edit = True
        shell.can_edit = False
        return shell

    def admin_save_plan(self, admin: User, employee_id: int, year: int, month: int, payload: PlanSave) -> PlanOut:
        owner = self._admin_target(admin, employee_id)
        return self._save(admin, owner, year, month, payload)

    def admin_submit_plan(self, admin: User, employee_id: int, year: int, month: int) -> PlanOut:
        owner = self._admin_target(admin, employee_id)
        return self._submit(admin, owner, year, month)

    def _save(self, actor: User, user: User, year: int, month: int, payload: PlanSave) -> PlanOut:
        """Save the full month for ``user`` (the plan owner). ``actor`` is who performs it (Admin on behalf, or the owner)."""
        on_behalf = actor.id != user.id
        if not on_behalf:
            self._check_month_open(year, month)
        plan = self._get_or_create_plan(user, year, month, actor)
        allowed = ADMIN_EDITABLE if on_behalf else EDITABLE
        if plan.status not in allowed:
            raise _err(status.HTTP_409_CONFLICT,
                       f"This plan is {plan.status.lower()} and can no longer be edited."
                       + (" Reopen it first." if on_behalf and plan.status == "APPROVED" else ""))
        if payload.row_version is not None and payload.row_version != plan.row_version:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This plan was changed by someone else. Reload it and try again.")
        days = [_day_from_input(e) for e in payload.entries]
        problems = self._entry_problems(
            plan, user, days, active_assigned_area_ids(self.db, user.id),
            self.working_with_options(plan.owner_role, user.id),
        )
        if problems:
            self.db.rollback()
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "; ".join(problems))
        existing = {e.work_date: e for e in self.db.query(TpPlanEntry).filter(TpPlanEntry.plan_id == plan.id)}
        stored = dict(zip(existing, self._stored_days(list(existing.values())), strict=True))
        before = {d: (*stored[d][1:], r.remarks) for d, r in existing.items()}
        remarks_of = {e.work_date: (e.remarks or "").strip() or None for e in payload.entries}
        dropped = [row for d, row in existing.items() if d not in remarks_of]
        locked = self._dates_with_history([row.id for row in dropped])
        if locked:
            self.db.rollback()
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY,
                       "These dates have area change requests and cannot be removed (mark them as a non-working day "
                       "instead): " + ", ".join(sorted(d.isoformat() for d in locked)))
        for day in days:
            row = existing.get(day[0])
            if row is None:
                row = TpPlanEntry(plan_id=plan.id, work_date=day[0], created_by=actor.id)
                self.db.add(row)  # flushed by _write_day once the day's fields satisfy CK_tpe_area_source
            self._write_day(row, day, actor.id)
            row.remarks = remarks_of[day[0]]
            row.updated_by = actor.id
        if dropped:
            # Visits, refusal records and deviations keep their history but lose the link to a date that no
            # longer exists (the foreign keys have no ON DELETE action: SQL Server rejects multiple cascade paths).
            ids = [row.id for row in dropped]
            self.db.query(DcrVisit).filter(DcrVisit.plan_entry_id.in_(ids)).update(
                {DcrVisit.plan_entry_id: None}, synchronize_session=False)
            self.db.query(TpVisitRejection).filter(TpVisitRejection.plan_entry_id.in_(ids)).update(
                {TpVisitRejection.plan_entry_id: None}, synchronize_session=False)
            self.db.query(RouteDeviation).filter(RouteDeviation.plan_entry_id.in_(ids)).update(
                {RouteDeviation.plan_entry_id: None}, synchronize_session=False)
            self.db.query(TpEntryArea).filter(TpEntryArea.entry_id.in_(ids)).delete(synchronize_session=False)
            self.db.query(TpEntryWorkingWith).filter(TpEntryWorkingWith.entry_id.in_(ids)).delete(
                synchronize_session=False)
            for row in dropped:
                self.db.delete(row)
        after = {d[0]: (*(d[1:] if d[1] == "WORKING" else (d[1], [], [], [])), remarks_of[d[0]]) for d in days}
        added = sorted(d.isoformat() for d in after if d not in before)
        removed = sorted(d.isoformat() for d in before if d not in after)
        changed = sorted(d.isoformat() for d in after if d in before and after[d] != before[d])
        plan.row_version += 1
        plan.updated_by = actor.id
        detail: dict = {"entries": len(payload.entries), "added": added, "changed": changed, "removed": removed}
        if on_behalf:
            detail["on_behalf_of"] = user.id
        self._log(plan.id, "ADMIN_EDITED" if on_behalf else "DRAFT_SAVED", actor, from_status=plan.status,
                  to_status=plan.status, detail=detail)
        if on_behalf:
            AuditService.record(self.db, user_id=actor.id, module="TOUR_PLAN", action="ADMIN_EDITED",
                                entity_type="TpMonthlyPlan", entity_id=str(plan.id),
                                summary=f"Admin edited {user.full_name}'s {_label(year, month)} Tour Plan")
        self.db.commit()
        self.db.refresh(plan)
        return self._plan_out(plan, actor)

    def submit_my_plan(self, user: User, year: int, month: int) -> PlanOut:
        self._require_owner(user)
        return self._submit(user, user, year, month)

    def _submit(self, actor: User, user: User, year: int, month: int) -> PlanOut:
        on_behalf = actor.id != user.id
        plan = (
            self.db.query(TpMonthlyPlan)
            .filter(TpMonthlyPlan.employee_id == user.id, TpMonthlyPlan.plan_year == year,
                    TpMonthlyPlan.plan_month == month, TpMonthlyPlan.is_deleted == False)  # noqa: E712
            .first()
        )
        if plan is None:
            raise _err(status.HTTP_404_NOT_FOUND, "There is no Tour Plan to submit for this month. Save a draft first.")
        if plan.status == "SUBMITTED":
            return self._plan_out(plan, actor)  # a retry: already submitted, nothing new to record or notify
        if plan.status == "APPROVED":
            raise _err(status.HTTP_409_CONFLICT, "This plan is already approved.")
        if not on_behalf:
            self._check_month_open(year, month)
            if calendar_rules.cutoff_passed(self.db, year, month) and plan.cutoff_override_at is None:
                deadline = calendar_rules.submission_deadline(self.db, year, month)
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY,
                           f"The submission deadline for the {_label(year, month)} Tour Plan was "
                           f"{deadline:%d %b %Y}. Ask your Admin to allow a late submission.")
        manager = self.active_manager(user.id) if plan.owner_role == "MR" else None
        if plan.owner_role == "MR" and manager is None:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY,
                       "No Manager is assigned to you, so the plan cannot be submitted. Please contact your Admin.")
        entries = self.db.query(TpPlanEntry).filter(TpPlanEntry.plan_id == plan.id).all()
        if not entries:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Add at least one date before submitting the plan.")
        problems = self._entry_problems(
            plan, user, self._stored_days(entries), active_assigned_area_ids(self.db, user.id),
            self.working_with_options(plan.owner_role, user.id),
        )
        if problems:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "; ".join(problems))
        previous = plan.status
        count = plan.submission_count + 1
        ok = self._transition(
            plan, EDITABLE, status="SUBMITTED", submitted_at=utc_now(), submission_count=count,
            reviewer_manager_id=manager.id if manager else None, decided_at=None, decided_by=None,
            updated_by=actor.id,
        )
        if not ok:
            self.db.rollback()
            return self._plan_out(self.db.get(TpMonthlyPlan, plan.id), actor)
        self._log(plan.id, "SUBMITTED", actor, from_status=previous, to_status="SUBMITTED",
                  detail={"submission": count, "reviewer_id": manager.id if manager else None,
                          **({"on_behalf_of": user.id} if on_behalf else {}),
                          **({"late_submission_allowed_by": plan.cutoff_override_by}
                             if plan.cutoff_override_at is not None else {})})
        label = _label(year, month)
        recipients = [manager.id] if manager else active_admin_ids(self.db)
        self.notifier.send(
            recipients, title="Tour Plan submitted",
            body=f"{user.full_name} submitted the {label} Tour Plan for your approval.",
            reference_id=f"tp:{plan.id}:SUBMITTED:{count}",
        )
        self.db.commit()
        self.notifier.flush_push()
        self.db.refresh(plan)
        return self._plan_out(plan, actor)

    # ================================================================== listing and viewing
    def list_plans(
        self, user: User, *, scope: str, year: int | None, month: int | None, status_filter: str | None,
        owner_role: str | None, employee_id: int | None, manager_id: int | None, search: str | None,
        skip: int, limit: int, area_id: int | None = None,
    ) -> PlanList:
        q = self.db.query(TpMonthlyPlan).filter(TpMonthlyPlan.is_deleted == False)  # noqa: E712
        team: set[int] | None = None
        if _role(user) == "MANAGER":
            team = set(active_team_mr_ids(self.db, user.id))
        if scope == "mine":
            self._require_owner(user)
            q = q.filter(TpMonthlyPlan.employee_id == user.id)
        elif scope == "review":
            if _is_admin(user):
                q = q.filter(TpMonthlyPlan.owner_role == "MANAGER")
            elif _role(user) == "MANAGER":
                q = q.filter(TpMonthlyPlan.owner_role == "MR", TpMonthlyPlan.employee_id.in_(team or {0}))
            else:
                raise _err(status.HTTP_403_FORBIDDEN, "You do not review Tour Plans.")
        else:
            ids = self._scope_ids(user)
            if ids is not None:
                q = q.filter(TpMonthlyPlan.employee_id.in_(ids))
        if year is not None:
            q = q.filter(TpMonthlyPlan.plan_year == year)
        if month is not None:
            q = q.filter(TpMonthlyPlan.plan_month == month)
        if status_filter:
            q = q.filter(TpMonthlyPlan.status == status_filter.upper())
        if owner_role:
            q = q.filter(TpMonthlyPlan.owner_role == owner_role.upper())
        if employee_id is not None:
            q = q.filter(TpMonthlyPlan.employee_id == employee_id)
        if area_id is not None:
            q = q.filter(or_(
                TpMonthlyPlan.id.in_(self.db.query(TpPlanEntry.plan_id).filter(TpPlanEntry.area_id == area_id)),
                TpMonthlyPlan.id.in_(
                    self.db.query(TpPlanEntry.plan_id).join(TpEntryArea, TpEntryArea.entry_id == TpPlanEntry.id)
                    .filter(TpEntryArea.area_id == area_id)),
            ))
        if manager_id is not None:
            q = q.filter(or_(
                TpMonthlyPlan.reviewer_manager_id == manager_id,
                TpMonthlyPlan.employee_id.in_(active_team_mr_ids(self.db, manager_id) or [0]),
            ))
        if search and search.strip():
            like = f"%{search.strip().lower()}%"
            q = q.join(User, User.id == TpMonthlyPlan.employee_id).filter(
                or_(func.lower(User.full_name).like(like), func.lower(User.registration_code).like(like)))
        total = q.count()
        plans = (
            q.order_by(TpMonthlyPlan.plan_year.desc(), TpMonthlyPlan.plan_month.desc(), TpMonthlyPlan.id.desc())
            .offset(skip).limit(limit).all()
        )
        users = self._users({p.employee_id for p in plans} | {p.reviewer_manager_id for p in plans}
                            | {p.decided_by for p in plans} | {p.created_by for p in plans}
                            | {p.updated_by for p in plans})
        counts = self._counts([p.id for p in plans])
        return PlanList(items=[self._summary(p, users, counts, user, team) for p in plans], total=total)

    def get_plan(self, user: User, plan_id: int) -> PlanOut:
        return self._plan_out(self._plan_for(user, plan_id), user)

    def history(self, user: User, plan_id: int) -> list[HistoryOut]:
        plan = self._plan_for(user, plan_id)
        rows = (
            self.db.query(TpHistory).filter(TpHistory.plan_id == plan.id)
            .order_by(TpHistory.occurred_at, TpHistory.id).all()
        )
        users = self._users({r.actor_id for r in rows})
        return [
            HistoryOut(
                id=r.id, action=r.action, from_status=r.from_status, to_status=r.to_status,
                actor=_person(users.get(r.actor_id)), occurred_at=r.occurred_at, remarks=r.remarks,
                entry_id=r.entry_id, area_request_id=r.area_request_id, change_request_id=r.change_request_id,
                detail=json.loads(r.detail_json) if r.detail_json else None,
            )
            for r in rows
        ]

    # ================================================================== decision on a monthly plan
    def _decide_plan(self, user: User, plan_id: int, approve: bool, remarks: str | None, *, returned: bool = False) -> PlanOut:
        plan = self._plan_for(user, plan_id)
        if plan.employee_id == user.id:
            raise _err(status.HTTP_403_FORBIDDEN, "You cannot approve, reject or return your own Tour Plan.")
        # Authority first, so a wrong role is told "no" rather than "already decided".
        allowed = (
            _is_admin(user)
            or (_role(user) == "MANAGER" and plan.owner_role == "MR"
                and is_active_team_member(self.db, user.id, plan.employee_id))
        )
        if not allowed:
            raise _err(status.HTTP_403_FORBIDDEN, "You are not the approver of this Tour Plan.")
        remarks = (remarks or "").strip() or None
        if not approve and not remarks:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY,
                       f"A reason is required to {'return' if returned else 'reject'} a Tour Plan.")
        if plan.status != "SUBMITTED":
            raise _err(status.HTTP_409_CONFLICT, f"This plan is {plan.status.lower()}, not awaiting a decision.")
        if approve:
            held = active_assigned_area_ids(self.db, plan.employee_id)
            stale = sorted(
                d[0].isoformat()
                for d in self._stored_days(self.db.query(TpPlanEntry).filter(TpPlanEntry.plan_id == plan.id).all())
                if any(a not in held for a in d[2])
            )
            if stale:
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY,
                           "These dates use an area that is no longer assigned to the employee: " + ", ".join(stale))
        new_status = "APPROVED" if approve else ("RETURNED" if returned else "REJECTED")
        previous_reviewer = plan.reviewer_manager_id
        values: dict = {"status": new_status, "decided_at": utc_now(), "decided_by": user.id,
                        "decision_remarks": remarks, "updated_by": user.id}
        if _role(user) == "MANAGER":
            values["reviewer_manager_id"] = user.id  # the Manager actually in charge at decision time
        if not self._transition(plan, ("SUBMITTED",), **values):
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This plan was already decided by someone else.")
        self._log(plan.id, new_status, user, from_status="SUBMITTED", to_status=new_status, remarks=remarks,
                  detail={"reviewer_at_submit": previous_reviewer,
                          **({"admin_override": True} if _is_admin(user) and plan.owner_role == "MR" else {})})
        label = _label(plan.plan_year, plan.plan_month)
        verb = "approved" if approve else ("returned for correction" if returned else "rejected")
        self.notifier.send(
            [plan.employee_id],
            title=f"Tour Plan {verb}",
            body=(f"Your {label} Tour Plan was approved by {user.full_name}." if approve
                  else f"Your {label} Tour Plan was {verb} by {user.full_name}. Reason: {remarks}"),
            reference_id=f"tp:{plan.id}:{new_status}:{plan.submission_count}",
        )
        AuditService.record(self.db, user_id=user.id, module="TOUR_PLAN", action=new_status,
                            entity_type="TpMonthlyPlan", entity_id=str(plan.id),
                            summary=f"{new_status} Tour Plan {plan.id}")
        self.db.commit()
        self.notifier.flush_push()
        self.db.refresh(plan)
        return self._plan_out(plan, user)

    def approve_plan(self, user: User, plan_id: int, remarks: str | None) -> PlanOut:
        return self._decide_plan(user, plan_id, True, remarks)

    def reject_plan(self, user: User, plan_id: int, remarks: str | None) -> PlanOut:
        return self._decide_plan(user, plan_id, False, remarks)

    def return_plan(self, user: User, plan_id: int, remarks: str | None) -> PlanOut:
        """Send a submitted plan back for correction (the owner edits and resubmits)."""
        return self._decide_plan(user, plan_id, False, remarks, returned=True)

    def reopen_plan(self, admin: User, plan_id: int, remarks: str) -> PlanOut:
        """Admin only: make an approved / rejected / returned plan editable again (a reason is mandatory)."""
        if not _is_admin(admin):
            raise _err(status.HTTP_403_FORBIDDEN, "Only Admin can reopen a Tour Plan.")
        plan = self._plan_for(admin, plan_id)
        remarks = (remarks or "").strip()
        if len(remarks) < 3:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "A reason is required to reopen a Tour Plan.")
        previous = plan.status
        if previous not in REOPENABLE:
            raise _err(status.HTTP_409_CONFLICT, f"A {previous.lower()} plan cannot be reopened.")
        if not self._transition(plan, REOPENABLE, status="DRAFT", decided_at=None, decided_by=None,
                                decision_remarks=None, updated_by=admin.id):
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This plan was changed by someone else. Reload it and try again.")
        self._log(plan.id, "REOPENED", admin, from_status=previous, to_status="DRAFT", remarks=remarks)
        label = _label(plan.plan_year, plan.plan_month)
        self.notifier.send(
            [plan.employee_id], title="Tour Plan reopened",
            body=f"Your {label} Tour Plan was reopened by {admin.full_name}. Reason: {remarks}",
            reference_id=f"tp:{plan.id}:REOPENED:{plan.row_version}",
        )
        AuditService.record(self.db, user_id=admin.id, module="TOUR_PLAN", action="REOPENED",
                            entity_type="TpMonthlyPlan", entity_id=str(plan.id),
                            summary=f"Reopened Tour Plan {plan.id} ({previous} -> DRAFT)")
        self.db.commit()
        self.notifier.flush_push()
        self.db.refresh(plan)
        return self._plan_out(plan, admin)

    # ================================================================== dashboard and organisation-wide history
    def summary(self, user: User, year: int | None, month: int | None) -> PlanSummaryStats:
        ids = self._scope_ids(user)
        q = self.db.query(TpMonthlyPlan.owner_role, TpMonthlyPlan.status, func.count(TpMonthlyPlan.id)).filter(
            TpMonthlyPlan.is_deleted == False)  # noqa: E712
        if ids is not None:
            q = q.filter(TpMonthlyPlan.employee_id.in_(ids))
        if year is not None:
            q = q.filter(TpMonthlyPlan.plan_year == year)
        if month is not None:
            q = q.filter(TpMonthlyPlan.plan_month == month)
        out = PlanSummaryStats()
        for role, st, n in q.group_by(TpMonthlyPlan.owner_role, TpMonthlyPlan.status).all():
            if role == "MR":
                out.mr_plans += n
            else:
                out.manager_plans += n
            if hasattr(out, st.lower()):
                setattr(out, st.lower(), getattr(out, st.lower()) + n)
        areq = self.db.query(func.count(TpAreaRequest.id)).filter(
            TpAreaRequest.status == "PENDING", TpAreaRequest.is_deleted == False)  # noqa: E712
        creq = self.db.query(func.count(TpChangeRequest.id)).filter(
            TpChangeRequest.status == "PENDING", TpChangeRequest.is_deleted == False)  # noqa: E712
        if ids is not None:
            areq = areq.filter(TpAreaRequest.employee_id.in_(ids))
            creq = creq.filter(TpChangeRequest.employee_id.in_(ids))
        out.pending_area_requests = areq.scalar() or 0
        out.pending_change_requests = creq.scalar() or 0
        return out

    def all_history(
        self, user: User, *, employee_id: int | None, action: str | None, year: int | None, month: int | None,
        skip: int, limit: int,
    ) -> PlanHistoryList:
        """History of every plan the caller may see (Admin: all). Read-only."""
        q = self.db.query(TpHistory, TpMonthlyPlan).join(TpMonthlyPlan, TpMonthlyPlan.id == TpHistory.plan_id).filter(
            TpMonthlyPlan.is_deleted == False)  # noqa: E712
        ids = self._scope_ids(user)
        if ids is not None:
            q = q.filter(TpMonthlyPlan.employee_id.in_(ids))
        if employee_id is not None:
            q = q.filter(TpMonthlyPlan.employee_id == employee_id)
        if action:
            q = q.filter(TpHistory.action == action.upper())
        if year is not None:
            q = q.filter(TpMonthlyPlan.plan_year == year)
        if month is not None:
            q = q.filter(TpMonthlyPlan.plan_month == month)
        total = q.count()
        rows = q.order_by(TpHistory.occurred_at.desc(), TpHistory.id.desc()).offset(skip).limit(limit).all()
        users = self._users({h.actor_id for h, _ in rows} | {p.employee_id for _, p in rows})
        return PlanHistoryList(total=total, items=[
            PlanHistoryRow(
                id=h.id, action=h.action, from_status=h.from_status, to_status=h.to_status,
                actor=_person(users.get(h.actor_id)), occurred_at=h.occurred_at, remarks=h.remarks,
                entry_id=h.entry_id, area_request_id=h.area_request_id, change_request_id=h.change_request_id,
                detail=json.loads(h.detail_json) if h.detail_json else None,
                plan_id=p.id, employee=_person(users.get(p.employee_id)), year=p.plan_year, month=p.plan_month,
            )
            for h, p in rows
        ])

    # ================================================================== new-area requests
    def create_area_request(self, user: User, payload: AreaRequestCreate) -> AreaRequestOut:
        self._require_owner(user)
        self._check_month_open(payload.year, payload.month)
        if (payload.planned_date.year, payload.planned_date.month) != (payload.year, payload.month):
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The planned date must fall inside the planning month.")
        if payload.planned_date < ist_today():
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The planned date cannot be in the past.")
        held = active_assigned_area_ids(self.db, user.id)
        area_id, state_id, district_id, city_id, name = self._resolve_requested_area(payload, held)
        plan = self._get_or_create_plan(user, payload.year, payload.month)
        if plan.status not in EDITABLE:
            raise _err(status.HTTP_409_CONFLICT,
                       "This plan is already submitted or approved. Use an area change request instead.")
        if (self.db.query(TpAreaRequest.id)
                .filter(TpAreaRequest.plan_id == plan.id, TpAreaRequest.planned_date == payload.planned_date,
                        TpAreaRequest.status == "PENDING").first()):
            raise _err(status.HTTP_409_CONFLICT, "A new-area request for this date is already waiting for Admin.")
        manager = self.active_manager(user.id) if plan.owner_role == "MR" else None
        req = TpAreaRequest(
            plan_id=plan.id, employee_id=user.id, manager_id=manager.id if manager else None,
            planned_date=payload.planned_date, state_id=state_id, district_id=district_id, city_id=city_id,
            area_id=area_id, requested_area_name=name, reason=payload.reason.strip(), status="PENDING",
            created_by=user.id,
        )
        self.db.add(req)
        try:
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "A new-area request for this date is already waiting for Admin.") from None
        self._log(plan.id, "AREA_REQUESTED", user, area_request_id=req.id, to_status="PENDING",
                  remarks=req.reason, detail={"planned_date": payload.planned_date, "area_id": area_id, "name": name})
        shown = self._requested_label(req)
        self.notifier.send(
            [*active_admin_ids(self.db), manager.id if manager else None],
            title="New area requested",
            body=(f"{user.full_name} requested a new area ({shown}) for {payload.planned_date:%d %b %Y} "
                  f"in the {_label(payload.year, payload.month)} Tour Plan. Reason: {req.reason}"),
            reference_id=f"tpar:{req.id}:CREATED",
        )
        self.db.commit()
        self.notifier.flush_push()
        return self._area_requests_out([req])[0]

    def _requested_label(self, req: TpAreaRequest) -> str:
        parts = []
        if req.area_id:
            ref = area_refs(self.db, [req.area_id]).get(req.area_id)
            if ref:
                parts = [ref.name, ref.city, ref.state]
        if not parts:
            city = self.db.get(City, req.city_id) if req.city_id else None
            state = self.db.get(State, req.state_id)
            parts = [req.requested_area_name or "", city.name.strip() if city else "", state.name.strip() if state else ""]
        return ", ".join(p for p in parts if p)

    def _resolve_requested_area(self, payload: AreaRequestCreate, held: set[int]):
        """Validate the requested location against the master data; never creates or edits a master record."""
        bad = status.HTTP_422_UNPROCESSABLE_ENTITY
        if payload.area_id is not None:
            area = usable_area(self.db, payload.area_id)
            if area is None:
                raise _err(bad, "The selected area does not exist or is inactive.")
            if area.id in held:
                raise _err(bad, "This area is already assigned to you. Select it directly in your plan.")
            city = self.db.get(City, area.city_id)
            return area.id, city.state_id, city.district_id, city.id, None
        if not (payload.state_id and payload.city_id and payload.requested_area_name):
            raise _err(bad, "Choose an existing area, or give the state, city and name of the new area.")
        state = self.db.get(State, payload.state_id)
        city = self.db.get(City, payload.city_id)
        if state is None or state.is_deleted or city is None or city.is_deleted:
            raise _err(bad, "The selected state or city does not exist.")
        if city.state_id != state.id:
            raise _err(bad, "The selected city does not belong to the selected state.")
        district_id = payload.district_id
        if district_id is not None:
            district = self.db.get(District, district_id)
            if district is None or district.is_deleted or district.state_id != state.id:
                raise _err(bad, "The selected district does not belong to the selected state.")
            if city.district_id is not None and city.district_id != district_id:
                raise _err(bad, "The selected city does not belong to the selected district.")
        name = payload.requested_area_name
        match = self._master_match(city.id, name)
        if match is not None:  # already in the master data: reuse it, never make a duplicate
            if match.id in held:
                raise _err(bad, f"'{match.name.strip()}' is already assigned to you. Select it directly in your plan.")
            return match.id, state.id, district_id or city.district_id, city.id, name
        return None, state.id, district_id or city.district_id, city.id, name

    def _master_match(self, city_id: int | None, name: str | None) -> Area | None:
        """The active master area with this name (case/space-insensitive) in this city, if there is one."""
        key = (name or "").strip().lower()
        if city_id is None or not key:
            return None
        return (
            self.db.query(Area)
            .filter(Area.city_id == city_id, func.lower(func.trim(Area.name)) == key,
                    Area.is_deleted == False, Area.is_active == true())  # noqa: E712
            .order_by(Area.id)
            .first()
        )

    def _pending_matches(self, reqs: list[TpAreaRequest]) -> dict[int, int]:
        """Request id -> master area id, for PENDING name-only requests whose area has since been added to the
        master data (the request only matched once, when it was made). Read-only: nothing is linked until approval."""
        open_reqs = [r for r in reqs if r.status == "PENDING" and r.area_id is None
                     and r.city_id is not None and (r.requested_area_name or "").strip()]
        if not open_reqs:
            return {}
        by_key: dict[tuple[int, str], int] = {}
        rows = (
            self.db.query(Area.id, Area.city_id, Area.name)
            .filter(Area.city_id.in_({r.city_id for r in open_reqs}),
                    Area.is_deleted == False, Area.is_active == true())  # noqa: E712
            .order_by(Area.id)
        )
        for area_id, city_id, name in rows:
            by_key.setdefault((city_id, (name or "").strip().lower()), area_id)
        out = {}
        for r in open_reqs:
            hit = by_key.get((r.city_id, r.requested_area_name.strip().lower()))
            if hit:
                out[r.id] = hit
        return out

    def _create_requested_area(self, req: TpAreaRequest, admin: User) -> int:
        """Admin approval with "add to the Areas master": create the requested area under the requested city.
        Same rules as the Areas master (an Admin-only write); runs in the approval's transaction."""
        bad = status.HTTP_422_UNPROCESSABLE_ENTITY
        name = (req.requested_area_name or "").strip()
        city = self.db.get(City, req.city_id) if req.city_id else None
        if not name or city is None or city.is_deleted:
            raise _err(bad, "The request has no usable city and area name to add to the master data.")
        if len(name) > 100:
            raise _err(bad, "The requested area name is too long for the Areas master (max 100 characters).")
        area = Area(city_id=city.id, name=name, is_active=True, created_by=admin.id)
        self.db.add(area)
        self.db.flush()
        return area.id

    def withdraw_area_request(self, user: User, request_id: int) -> AreaRequestOut:
        req = self.db.get(TpAreaRequest, request_id)
        if req is None or req.employee_id != user.id:
            raise _err(status.HTTP_404_NOT_FOUND, "Area request not found")
        if req.status != "PENDING":
            raise _err(status.HTTP_409_CONFLICT, f"This request is already {req.status.lower()}.")
        changed = (
            self.db.query(TpAreaRequest)
            .filter(TpAreaRequest.id == request_id, TpAreaRequest.status == "PENDING")
            .update({"status": "WITHDRAWN", "row_version": TpAreaRequest.row_version + 1, "updated_by": user.id},
                    synchronize_session=False)
        )
        if changed != 1:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This request was just decided.")
        self.db.expire(req)
        self._log(req.plan_id, "AREA_REQUEST_WITHDRAWN", user, area_request_id=req.id, from_status="PENDING",
                  to_status="WITHDRAWN")
        self.db.commit()
        return self._area_requests_out([req])[0]

    def decide_area_request(self, admin: User, request_id: int, payload: AreaRequestDecision) -> AreaRequestOut:
        if not _is_admin(admin):
            raise _err(status.HTTP_403_FORBIDDEN, "Only an Admin can decide a new-area request.")
        req = self.db.get(TpAreaRequest, request_id)
        if req is None:
            raise _err(status.HTTP_404_NOT_FOUND, "Area request not found")
        if req.status != "PENDING":
            raise _err(status.HTTP_409_CONFLICT, f"This request is already {req.status.lower()}.")
        remarks = (payload.remarks or "").strip() or None
        bad = status.HTTP_422_UNPROCESSABLE_ENTITY
        area_id = req.area_id
        assignment_id: int | None = None
        created_area = False
        if payload.decision == "REJECTED":
            if not remarks:
                raise _err(bad, "A reason is required to reject a request.")
        else:
            area_id = payload.area_id or req.area_id
            if area_id is None:  # the area may have been added to the master after the request was made
                match = self._master_match(req.city_id, req.requested_area_name)
                area_id = match.id if match else None
            if area_id is None and payload.create_area:
                area_id = self._create_requested_area(req, admin)
                created_area = True
            if area_id is None:
                raise _err(bad, "This area is not in the master data yet. Add it to the Areas master "
                                "or link an existing area, then approve.")
            area = usable_area(self.db, area_id)
            if area is None:
                raise _err(bad, "The selected area does not exist or is inactive.")
            if req.city_id is not None and area.city_id != req.city_id:
                raise _err(bad, "The selected area is not in the city that was requested.")
            if payload.assign_to_employee:
                result = EmployeeAreaService(self.db).assign(
                    AreaAssignmentCreate(employee_id=req.employee_id, area_ids=[area_id],
                                     notes=f"Approved from new-area request {req.id}"),
                    admin, commit=False,
                ).results[0]
                if result.status == "REJECTED":
                    raise _err(bad, result.reason or "The area could not be assigned.")
                if result.status == "ASSIGNED":
                    assignment_id = result.assignment_id
        values = {"status": payload.decision, "decided_by": admin.id, "decided_at": utc_now(),
                  "decision_remarks": remarks, "area_id": area_id, "updated_by": admin.id,
                  "row_version": TpAreaRequest.row_version + 1}
        if assignment_id:
            values["resolved_assignment_id"] = assignment_id
        changed = (
            self.db.query(TpAreaRequest)
            .filter(TpAreaRequest.id == req.id, TpAreaRequest.status == "PENDING")
            .update(values, synchronize_session=False)
        )
        if changed != 1:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This request was already decided.")
        self.db.expire(req)
        self._log(req.plan_id, f"AREA_REQUEST_{payload.decision}", admin, area_request_id=req.id,
                  from_status="PENDING", to_status=payload.decision, remarks=remarks,
                  detail={"area_id": area_id, "assigned": bool(assignment_id), "created_area": created_area})
        employee = self.db.get(User, req.employee_id)
        self.notifier.send(
            [req.employee_id, req.manager_id if _role(employee) == "MR" else None],
            title=f"New area {payload.decision.lower()}",
            body=(f"The new-area request ({self._requested_label(req)}) for {req.planned_date:%d %b %Y} by "
                  f"{employee.full_name} was {payload.decision.lower()} by Admin."
                  + (f" Reason: {remarks}" if remarks else "")),
            reference_id=f"tpar:{req.id}:{payload.decision}",
        )
        self.db.commit()
        self.notifier.flush_push()
        return self._area_requests_out([req])[0]

    def list_area_requests(self, user: User, *, status_filter: str | None, year: int | None, month: int | None,
                           employee_id: int | None, skip: int, limit: int) -> list[AreaRequestOut]:
        q = self.db.query(TpAreaRequest)
        ids = self._scope_ids(user)
        if ids is not None:
            q = q.filter(TpAreaRequest.employee_id.in_(ids))
        if status_filter:
            q = q.filter(TpAreaRequest.status == status_filter.upper())
        if employee_id is not None:
            q = q.filter(TpAreaRequest.employee_id == employee_id)
        if year is not None or month is not None:
            q = q.join(TpMonthlyPlan, TpMonthlyPlan.id == TpAreaRequest.plan_id)
            if year is not None:
                q = q.filter(TpMonthlyPlan.plan_year == year)
            if month is not None:
                q = q.filter(TpMonthlyPlan.plan_month == month)
        rows = q.order_by(TpAreaRequest.id.desc()).offset(skip).limit(limit).all()
        return self._area_requests_out(rows)

    # ================================================================== emergency change requests
    def _change_decider_ok(self, user: User, employee_id: int, owner_role: str) -> bool:
        """Admin decides any request; an MR's request is also decided by the MR's current Manager (D3)."""
        if user.id == employee_id:
            return False
        if _is_admin(user):
            return True
        return _role(user) == "MANAGER" and owner_role == "MR" and is_active_team_member(self.db, user.id, employee_id)

    def create_change_request(self, user: User, entry_id: int, payload: ChangeRequestCreate) -> ChangeRequestOut:
        self._require_owner(user)
        entry = self.db.get(TpPlanEntry, entry_id)
        plan = self.db.get(TpMonthlyPlan, entry.plan_id) if entry else None
        if entry is None or plan is None or plan.employee_id != user.id:
            raise _err(status.HTTP_404_NOT_FOUND, "Plan entry not found")
        bad = status.HTTP_422_UNPROCESSABLE_ENTITY
        if plan.status != "APPROVED":
            raise _err(status.HTTP_409_CONFLICT, "Only an approved plan needs a change request. Edit the draft instead.")
        if entry.day_type != "WORKING":
            raise _err(bad, "Only a working day has an area to change.")
        if entry.work_date < ist_today():
            raise _err(bad, "This date has already passed.")
        if usable_area(self.db, payload.to_area_id) is None:
            raise _err(bad, "The requested area does not exist or is inactive.")
        current = self._effective_areas(entry)
        if payload.to_area_id in current:
            raise _err(bad, "The requested area is already in the approved plan for this date.")
        if payload.from_area_id is not None:
            if payload.from_area_id not in current:
                raise _err(bad, "The area to replace is not in the approved plan for this date.")
            from_area = payload.from_area_id
        elif len(current) <= 1:
            from_area = current[0] if current else None
        else:
            raise _err(bad, "This date has several areas. Choose which one to replace.")
        if (self.db.query(TpChangeRequest.id)
                .filter(TpChangeRequest.entry_id == entry.id, TpChangeRequest.status == "PENDING").first()):
            raise _err(status.HTTP_409_CONFLICT, "A change request for this date is already waiting for a decision.")
        req = TpChangeRequest(entry_id=entry.id, employee_id=user.id, from_area_id=from_area,
                              to_area_id=payload.to_area_id, reason=payload.reason.strip(), status="PENDING",
                              created_by=user.id)
        self.db.add(req)
        try:
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT,
                       "A change request for this date is already waiting for a decision.") from None
        self._log(plan.id, "CHANGE_REQUESTED", user, entry_id=entry.id, change_request_id=req.id,
                  to_status="PENDING", remarks=req.reason,
                  detail={"from_area_id": from_area, "to_area_id": payload.to_area_id, "date": entry.work_date})
        manager = self.active_manager(user.id) if plan.owner_role == "MR" else None
        self.notifier.send(
            [manager.id] if manager else active_admin_ids(self.db), title="Area change requested",
            body=(f"{user.full_name} asked to change the approved area for {entry.work_date:%d %b %Y}. "
                  f"Reason: {req.reason}"),
            reference_id=f"tpcr:{req.id}:CREATED",
        )
        self.db.commit()
        self.notifier.flush_push()
        return self._change_requests_out([req], user)[0]

    def decide_change_request(self, user: User, change_id: int, payload: ChangeRequestDecision) -> ChangeRequestOut:
        req = self.db.get(TpChangeRequest, change_id)
        if req is None:
            raise _err(status.HTTP_404_NOT_FOUND, "Change request not found")
        entry = self.db.get(TpPlanEntry, req.entry_id)
        plan = self.db.get(TpMonthlyPlan, entry.plan_id)
        if not self._change_decider_ok(user, req.employee_id, plan.owner_role):
            if _role(user) == "MANAGER" and plan.owner_role == "MR" and user.id != req.employee_id:
                raise _err(status.HTTP_404_NOT_FOUND, "Change request not found")  # another team's request
            raise _err(status.HTTP_403_FORBIDDEN, "You cannot decide this area change request.")
        if req.status != "PENDING":
            raise _err(status.HTTP_409_CONFLICT, f"This request is already {req.status.lower()}.")
        remarks = (payload.remarks or "").strip() or None
        bad = status.HTTP_422_UNPROCESSABLE_ENTITY
        if payload.decision == "REJECTED":
            if not remarks:
                raise _err(bad, "A reason is required to reject a request.")
        else:
            if plan.status != "APPROVED":
                raise _err(status.HTTP_409_CONFLICT, "The plan is no longer approved.")
            if entry.work_date < ist_today():
                raise _err(bad, "This date has already passed.")
            if usable_area(self.db, req.to_area_id) is None:
                raise _err(bad, "The requested area no longer exists or is inactive.")
            if req.to_area_id not in active_assigned_area_ids(self.db, req.employee_id):
                raise _err(bad, "The area is not assigned to the employee yet. Ask Admin to assign it "
                                "(Employee Area Assignment), then approve.")
        changed = (
            self.db.query(TpChangeRequest)
            .filter(TpChangeRequest.id == req.id, TpChangeRequest.status == "PENDING")
            .update({"status": payload.decision, "decided_by": user.id, "decided_at": utc_now(),
                     "decision_remarks": remarks, "updated_by": user.id,
                     "row_version": TpChangeRequest.row_version + 1}, synchronize_session=False)
        )
        if changed != 1:
            self.db.rollback()
            raise _err(status.HTTP_409_CONFLICT, "This request was already decided.")
        if payload.decision == "APPROVED":  # one transaction: the request, the day and the history together
            self._apply_area_change(entry, req.from_area_id, req.to_area_id, user.id)
        self.db.expire(req)
        self._log(plan.id, f"CHANGE_{payload.decision}", user, entry_id=entry.id, change_request_id=req.id,
                  from_status="PENDING", to_status=payload.decision, remarks=remarks,
                  detail={"from_area_id": req.from_area_id, "to_area_id": req.to_area_id, "date": entry.work_date,
                          "decided_as": "ADMIN" if _is_admin(user) else "MANAGER"})
        employee = self.db.get(User, req.employee_id)
        manager = self.active_manager(req.employee_id) if plan.owner_role == "MR" else None
        manager_id = manager.id if manager else None
        self.notifier.send(
            [req.employee_id, manager_id if manager_id != user.id else None],
            title=f"Area change {payload.decision.lower()}",
            body=(f"The area change for {entry.work_date:%d %b %Y} requested by {employee.full_name} was "
                  f"{payload.decision.lower()} by {user.full_name}." + (f" Reason: {remarks}" if remarks else "")),
            reference_id=f"tpcr:{req.id}:{payload.decision}",
        )
        self.db.commit()
        self.notifier.flush_push()
        return self._change_requests_out([req], user)[0]

    def _apply_area_change(self, entry: TpPlanEntry, from_area: int | None, to_area: int, actor_id: int) -> None:
        """Replace ``from_area`` (an assigned area, or the area of an approved new-area request) by ``to_area``."""
        areas, people = self._children([entry.id])
        day = self._day_of(entry, areas, people)
        area_ids, request_ids = list(day[2]), list(day[3])
        if from_area in area_ids:
            area_ids[area_ids.index(from_area)] = to_area
        else:
            replaced = False
            for req in self.db.query(TpAreaRequest).filter(TpAreaRequest.id.in_(request_ids or [0])):
                if req.area_id == from_area and req.status == "APPROVED":
                    request_ids.remove(req.id)
                    area_ids.insert(0, to_area)
                    replaced = True
                    break
            if not replaced:
                area_ids.insert(0, to_area)
        self._write_day(entry, (day[0], day[1], list(dict.fromkeys(area_ids)), request_ids, day[4]), actor_id)
        entry.row_version += 1
        entry.updated_by = actor_id

    def _change_requests_out(self, reqs: list[TpChangeRequest], viewer: User | None = None) -> list[ChangeRequestOut]:
        if not reqs:
            return []
        entries = {e.id: e for e in self.db.query(TpPlanEntry).filter(TpPlanEntry.id.in_({r.entry_id for r in reqs}))}
        plans = {p.id: p for p in self.db.query(TpMonthlyPlan).filter(
            TpMonthlyPlan.id.in_({e.plan_id for e in entries.values()} or {0}))}
        users = self._users({r.employee_id for r in reqs} | {r.decided_by for r in reqs})
        refs = area_refs(self.db, {r.from_area_id for r in reqs} | {r.to_area_id for r in reqs})
        out = []
        for r in reqs:
            entry = entries.get(r.entry_id)
            plan = plans.get(entry.plan_id) if entry else None
            can = (viewer is not None and plan is not None and r.status == "PENDING"
                   and self._change_decider_ok(viewer, r.employee_id, plan.owner_role))
            out.append(ChangeRequestOut(
                id=r.id, entry_id=r.entry_id, plan_id=entry.plan_id if entry else None,
                work_date=entry.work_date if entry else None,
                employee=_person(users.get(r.employee_id)), from_area=refs.get(r.from_area_id),
                to_area=refs.get(r.to_area_id), reason=r.reason, status=r.status, created_at=r.created_at,
                decided_by=_person(users.get(r.decided_by)), decided_at=r.decided_at,
                decision_remarks=r.decision_remarks, can_decide=can,
            ))
        return out

    def list_change_requests(self, user: User, *, status_filter: str | None, employee_id: int | None,
                             skip: int, limit: int) -> list[ChangeRequestOut]:
        q = self.db.query(TpChangeRequest)
        ids = self._scope_ids(user)
        if ids is not None:
            q = q.filter(TpChangeRequest.employee_id.in_(ids))
        if status_filter:
            q = q.filter(TpChangeRequest.status == status_filter.upper())
        if employee_id is not None:
            q = q.filter(TpChangeRequest.employee_id == employee_id)
        return self._change_requests_out(q.order_by(TpChangeRequest.id.desc()).offset(skip).limit(limit).all(), user)

    # ================================================================== cutoff override and pre-fill
    def override_cutoff(self, admin: User, employee_id: int, year: int, month: int, payload: CutoffOverride) -> PlanOut:
        """Admin lets one plan be submitted after the submission cutoff. Logged in the plan history and audit."""
        owner = self._admin_target(admin, employee_id)
        if not calendar_rules.cutoff_passed(self.db, year, month):
            raise _err(status.HTTP_409_CONFLICT, "The submission deadline has not passed; no override is needed.")
        plan = self._get_or_create_plan(owner, year, month, admin)
        if plan.status not in EDITABLE:
            raise _err(status.HTTP_409_CONFLICT, f"This plan is {plan.status.lower()}; no override is needed.")
        if plan.cutoff_override_at is not None:
            return self._plan_out(plan, admin)
        remarks = payload.remarks.strip()
        plan.cutoff_override_by = admin.id
        plan.cutoff_override_at = utc_now()
        plan.cutoff_override_reason = remarks
        plan.updated_by = admin.id
        plan.row_version += 1
        deadline = calendar_rules.submission_deadline(self.db, year, month)
        self._log(plan.id, "CUTOFF_OVERRIDE", admin, from_status=plan.status, to_status=plan.status, remarks=remarks,
                  detail={"deadline": deadline, "on_behalf_of": owner.id})
        AuditService.record(self.db, user_id=admin.id, module="TOUR_PLAN", action="CUTOFF_OVERRIDE",
                            entity_type="TpMonthlyPlan", entity_id=str(plan.id),
                            summary=f"Allowed late submission of {owner.full_name}'s {_label(year, month)} Tour Plan")
        self.notifier.send(
            [owner.id], title="Late Tour Plan submission allowed",
            body=(f"{admin.full_name} allowed you to submit the {_label(year, month)} Tour Plan after the deadline. "
                  f"Reason: {remarks}"),
            reference_id=f"tp:{plan.id}:CUTOFF_OVERRIDE",
        )
        self.db.commit()
        self.notifier.flush_push()
        self.db.refresh(plan)
        return self._plan_out(plan, admin)

    def prefill(self, user: User, year: int, month: int, employee_id: int | None = None) -> PrefillOut:
        """Suggested holidays, weekly offs, approved leave and approved meetings of a month. Saves nothing."""
        if employee_id is not None:
            if not _is_admin(user):
                raise _err(status.HTTP_403_FORBIDDEN, "Only Admin can manage a plan on behalf of an employee.")
            target = self.db.get(User, employee_id)
            if target is None or target.is_deleted:
                raise _err(status.HTTP_404_NOT_FOUND, "Employee not found")
        elif _is_admin(user):
            target = None  # Admin has no plan of their own
        else:
            self._require_owner(user)
            target = user
        if target is None or _role(target) not in OWNER_ROLES:
            return PrefillOut(year=year, month=month, days=[])
        return PrefillOut(year=year, month=month,
                          days=calendar_rules.prefill_days(self.db, target.id, year, month))

    # ================================================================== failed-visit log
    def list_visit_rejections(self, user: User, *, reason_code: str | None, employee_id: int | None,
                              date_from: date | None, date_to: date | None, skip: int, limit: int) -> list[VisitRejectionOut]:
        q = self.db.query(TpVisitRejection)
        ids = self._scope_ids(user)
        if ids is not None:
            q = q.filter(TpVisitRejection.employee_id.in_(ids))
        if reason_code:
            q = q.filter(TpVisitRejection.reason_code == reason_code.upper())
        if employee_id is not None:
            q = q.filter(TpVisitRejection.employee_id == employee_id)
        if date_from:
            q = q.filter(TpVisitRejection.activity_date >= date_from)
        if date_to:
            q = q.filter(TpVisitRejection.activity_date <= date_to)
        rows = q.order_by(TpVisitRejection.id.desc()).offset(skip).limit(limit).all()
        users = self._users({r.employee_id for r in rows})
        names: dict[tuple[str, int], str] = {}
        for model, attr, label, kind in ((Doctor, "full_name", "doctor_id", "DOCTOR"),
                                         (Chemist, "shop_name", "chemist_id", "CHEMIST"),
                                         (Stockist, "agency_name", "stockist_id", "STOCKIST")):
            wanted = {getattr(r, label) for r in rows if getattr(r, label)}
            if wanted:
                for c in self.db.query(model).filter(model.id.in_(wanted)):
                    names[(kind, c.id)] = getattr(c, attr)
        out = []
        for r in rows:
            cid = r.doctor_id or r.chemist_id or r.stockist_id
            out.append(VisitRejectionOut(
                id=r.id, employee=_person(users.get(r.employee_id)), activity_date=r.activity_date,
                customer_type=r.customer_type, customer_id=cid,
                customer_name=names.get((r.customer_type or "", cid)) if cid else None,
                reason_code=r.reason_code, occurred_at=r.occurred_at, plan_entry_id=r.plan_entry_id,
            ))
        return out

    def employees_without_plan(self, user: User, year: int, month: int) -> list[TourPlanPersonRef]:
        """MR/Manager employees in scope who have no submitted/approved plan for the month (Admin monitoring)."""
        if not _is_admin(user) and _role(user) != "MANAGER":
            raise _err(status.HTTP_403_FORBIDDEN, "Not permitted")
        ids = self._scope_ids(user)
        planned = {
            r[0]
            for r in self.db.query(TpMonthlyPlan.employee_id).filter(
                TpMonthlyPlan.plan_year == year, TpMonthlyPlan.plan_month == month,
                TpMonthlyPlan.status.in_(("SUBMITTED", "APPROVED")), TpMonthlyPlan.is_deleted == False)  # noqa: E712
        }
        q = (
            self.db.query(User).join(Role, Role.id == User.role_id)
            .filter(Role.code.in_(OWNER_ROLES), User.is_active == true(), User.is_deleted == False)  # noqa: E712
        )
        if ids is not None:
            q = q.filter(User.id.in_([i for i in ids if i != user.id] or [0]))
        return [_person(u) for u in q.order_by(func.lower(User.full_name)).all() if u.id not in planned]
