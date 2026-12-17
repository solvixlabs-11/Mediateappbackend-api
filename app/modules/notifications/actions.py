"""Works out, for the signed-in user, which approval a notification is about and whether they may act on it now.

The server decides ``can_act`` (same rules as the real decision endpoints) so the app only shows Approve / Reject
when the call would be accepted, and shows the live status once someone has decided. Everything is looked up in
bulk for the page of notifications, never one query per notification.

Recognised ``reference_id`` formats (others simply have no ``action``):
  leave:{approval_request_id}:SUBMITTED | APPROVED | REJECTED
  tp:{plan_id}:SUBMITTED:{submission_no} | APPROVED | REJECTED | RETURNED : {submission_no}
  tpcr:{change_request_id}:CREATED | APPROVED | REJECTED     (an approved day's area change)
  tpar:{area_request_id}:CREATED | APPROVED | REJECTED       (a new-area request; only Admin decides it)
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.modules.approvals.models import ApprovalRequest
from app.modules.approvals.service import ApprovalService
from app.modules.leaves.models import LeaveRequest
from app.modules.masters.models import Area
from app.modules.notifications.models import Notification
from app.modules.notifications.schemas import NotificationAction, NotificationActionField
from app.modules.tourplan.models import TpAreaRequest, TpChangeRequest, TpMonthlyPlan, TpPlanEntry
from app.modules.tourplan.service import TourPlanService, _is_admin, may_decide_plan
from app.modules.users.models import User

_LEAVE_REF = re.compile(r"^leave:(\d+):(SUBMITTED|APPROVED|REJECTED)$")
_PLAN_REF = re.compile(r"^tp:(\d+):(SUBMITTED|APPROVED|REJECTED|RETURNED):(\d+)$")
_CHANGE_REF = re.compile(r"^tpcr:(\d+):(CREATED|APPROVED|REJECTED)$")
_AREA_REF = re.compile(r"^tpar:(\d+):(CREATED|APPROVED|REJECTED)$")
_MONTHS = ["", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_FINAL = {"APPROVED", "REJECTED", "RETURNED", "CANCELLED"}


def _d(value) -> str:
    return value.strftime("%d %b %Y")


def _leave_dates(leave: LeaveRequest) -> str:
    if leave.start_date == leave.end_date:
        return _d(leave.start_date)
    return f"{_d(leave.start_date)} to {_d(leave.end_date)}"


def resolve_actions(db: Session, user: User, notifications: Sequence[Notification]) -> dict[int, NotificationAction]:
    """Map notification id -> action, for the notifications that are about a Leave or a Tour Plan."""
    leave_refs: dict[int, tuple[int, str]] = {}
    plan_refs: dict[int, tuple[int, str, int]] = {}
    change_refs: dict[int, tuple[int, str]] = {}
    area_refs_: dict[int, tuple[int, str]] = {}
    for n in notifications:
        ref = n.reference_id or ""
        if m := _LEAVE_REF.match(ref):
            leave_refs[n.id] = (int(m.group(1)), m.group(2))
        elif m := _PLAN_REF.match(ref):
            plan_refs[n.id] = (int(m.group(1)), m.group(2), int(m.group(3)))
        elif m := _CHANGE_REF.match(ref):
            change_refs[n.id] = (int(m.group(1)), m.group(2))
        elif m := _AREA_REF.match(ref):
            area_refs_[n.id] = (int(m.group(1)), m.group(2))
    if not leave_refs and not plan_refs and not change_refs and not area_refs_:
        return {}

    actions: dict[int, NotificationAction] = {}

    # ---------------------------------------------------------------- leave
    if leave_refs:
        reqs = {
            r.id: r
            for r in db.query(ApprovalRequest)
            .filter(ApprovalRequest.id.in_({v[0] for v in leave_refs.values()}), ApprovalRequest.entity_type == "LEAVE")
            .all()
        }
        leaves = {
            lv.id: lv
            for lv in db.query(LeaveRequest).filter(LeaveRequest.id.in_({r.entity_id for r in reqs.values()})).all()
        }
        approvals = ApprovalService(db)
        for nid, (req_id, event) in leave_refs.items():
            req = reqs.get(req_id)
            leave = leaves.get(req.entity_id) if req else None
            if req is None or leave is None:
                continue
            approver = event == "SUBMITTED"
            status_ = req.status if approver else event
            fields = [
                NotificationActionField(label="Leave type", value=leave.leave_type.title()),
                NotificationActionField(label="Dates", value=_leave_dates(leave)),
                NotificationActionField(label="Days", value=f"{leave.days_count:g}"),
            ]
            if leave.reason:
                fields.append(NotificationActionField(label="Reason", value=leave.reason))
            if status_ == "REJECTED" and getattr(leave, "rejection_reason", None):
                fields.append(NotificationActionField(label="Rejection reason", value=leave.rejection_reason))
            actions[nid] = NotificationAction(
                kind="LEAVE",
                role="APPROVER" if approver else "REQUESTER",
                entity_id=req.id,
                status=status_,
                can_act=bool(approver and req.status == "PENDING" and approvals.may_decide(req, user)),
                label="Leave request",
                requester_name=leave.user.full_name if leave.user else None,
                fields=fields,
            )

    # ---------------------------------------------------------------- tour plan
    if plan_refs:
        plans = {
            p.id: p
            for p in db.query(TpMonthlyPlan).filter(TpMonthlyPlan.id.in_({v[0] for v in plan_refs.values()})).all()
        }
        names = {
            u.id: u.full_name
            for u in db.query(User).filter(User.id.in_({p.employee_id for p in plans.values()})).all()
        }
        working = dict(
            db.query(TpPlanEntry.plan_id, func.count(TpPlanEntry.id))
            .filter(
                TpPlanEntry.plan_id.in_(list(plans)),
                TpPlanEntry.day_type == "WORKING",
                TpPlanEntry.is_deleted == False,  # noqa: E712
            )
            .group_by(TpPlanEntry.plan_id)
            .all()
        ) if plans else {}
        for nid, (plan_id, event, count) in plan_refs.items():
            plan = plans.get(plan_id)
            if plan is None:
                continue
            approver = event == "SUBMITTED"
            if not approver:
                status_ = event
            elif plan.status == "SUBMITTED":
                status_ = "PENDING" if count == plan.submission_count else "CLOSED"
            else:
                status_ = plan.status if plan.status in _FINAL and count == plan.submission_count else "CLOSED"
            actions[nid] = NotificationAction(
                kind="TOURPLAN",
                role="APPROVER" if approver else "REQUESTER",
                entity_id=plan.id,
                status=status_,
                can_act=bool(approver and status_ == "PENDING" and may_decide_plan(db, user, plan)),
                label="Tour Plan",
                requester_name=names.get(plan.employee_id),
                fields=[
                    NotificationActionField(label="Month", value=f"{_MONTHS[plan.plan_month]} {plan.plan_year}"),
                    NotificationActionField(label="Working days", value=str(working.get(plan.id, 0))),
                    NotificationActionField(label="Submission", value=f"#{plan.submission_count}"),
                ],
            )

    # ---------------------------------------------------------------- area change of an approved day
    if change_refs:
        changes = {
            c.id: c
            for c in db.query(TpChangeRequest).filter(TpChangeRequest.id.in_({v[0] for v in change_refs.values()})).all()
        }
        entries = {
            e.id: e
            for e in db.query(TpPlanEntry).filter(TpPlanEntry.id.in_({c.entry_id for c in changes.values()})).all()
        }
        owner_roles = {
            p.id: p.owner_role
            for p in db.query(TpMonthlyPlan).filter(TpMonthlyPlan.id.in_({e.plan_id for e in entries.values()})).all()
        }
        area_ids = {c.from_area_id for c in changes.values() if c.from_area_id} | {c.to_area_id for c in changes.values()}
        area_names = {a.id: a.name for a in db.query(Area).filter(Area.id.in_(area_ids)).all()} if area_ids else {}
        people = {
            u.id: u.full_name for u in db.query(User).filter(User.id.in_({c.employee_id for c in changes.values()})).all()
        }
        planner = TourPlanService(db)
        for nid, (change_id, event) in change_refs.items():
            change = changes.get(change_id)
            entry = entries.get(change.entry_id) if change else None
            if change is None or entry is None:
                continue
            approver = event == "CREATED"
            live = "CANCELLED" if change.status == "WITHDRAWN" else change.status
            status_ = live if approver else event
            fields = [
                NotificationActionField(label="Date", value=_d(entry.work_date)),
                NotificationActionField(label="From", value=area_names.get(change.from_area_id, "—")),
                NotificationActionField(label="To", value=area_names.get(change.to_area_id, "—")),
                NotificationActionField(label="Reason", value=change.reason),
            ]
            if status_ == "REJECTED" and change.decision_remarks:
                fields.append(NotificationActionField(label="Rejection reason", value=change.decision_remarks))
            actions[nid] = NotificationAction(
                kind="CHANGE_REQUEST",
                role="APPROVER" if approver else "REQUESTER",
                entity_id=change.id,
                status=status_,
                can_act=bool(
                    approver
                    and status_ == "PENDING"
                    and planner._change_decider_ok(user, change.employee_id, owner_roles.get(entry.plan_id, ""))
                ),
                label="Area change request",
                requester_name=people.get(change.employee_id),
                fields=fields,
            )

    # ---------------------------------------------------------------- new-area request (Admin decides)
    if area_refs_:
        reqs = {
            r.id: r for r in db.query(TpAreaRequest).filter(TpAreaRequest.id.in_({v[0] for v in area_refs_.values()})).all()
        }
        people = {
            u.id: u.full_name for u in db.query(User).filter(User.id.in_({r.employee_id for r in reqs.values()})).all()
        }
        planner = TourPlanService(db)
        for nid, (req_id, event) in area_refs_.items():
            req = reqs.get(req_id)
            if req is None:
                continue
            approver = event == "CREATED"
            live = "CANCELLED" if req.status == "WITHDRAWN" else req.status
            status_ = live if approver else event
            fields = [
                NotificationActionField(label="Date", value=_d(req.planned_date)),
                NotificationActionField(label="Area", value=planner._requested_label(req) or "—"),
                NotificationActionField(label="Reason", value=req.reason),
            ]
            if status_ == "REJECTED" and req.decision_remarks:
                fields.append(NotificationActionField(label="Rejection reason", value=req.decision_remarks))
            actions[nid] = NotificationAction(
                kind="AREA_REQUEST",
                role="APPROVER" if approver else "REQUESTER",
                entity_id=req.id,
                status=status_,
                can_act=bool(approver and status_ == "PENDING" and _is_admin(user)),
                label="New area request",
                requester_name=people.get(req.employee_id),
                fields=fields,
            )
    return actions
