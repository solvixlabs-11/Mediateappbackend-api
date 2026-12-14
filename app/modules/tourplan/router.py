"""Monthly Tour Plan v2 endpoints (``/tour-plans``).

Static paths are declared before ``/{plan_id}``. Every write is added to the ``core/rbac.py`` allow-list for MR /
Manager; Admin-only actions are deliberately NOT on it (default deny) and also check the role in the service.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.tourplan.schemas import (
    AreaRequestCreate,
    AreaRequestDecision,
    AreaRequestOut,
    ChangeRequestCreate,
    ChangeRequestDecision,
    ChangeRequestOut,
    CutoffOverride,
    HistoryOut,
    MyAreasOut,
    PlanHistoryList,
    PlanList,
    PlanOut,
    PlanSave,
    PlanSummaryStats,
    PrefillOut,
    ReviewerOut,
    TourPlanDecision,
    TourPlanPersonRef,
    TourPlanReason,
    VisitRejectionOut,
)
from app.modules.tourplan.service import TourPlanService
from app.modules.users.models import User

router = APIRouter(prefix="/tour-plans", tags=["Tour Plan"])

Db = Depends(get_db)
Me = Depends(get_current_user)


@router.get("/my-areas", response_model=MyAreasOut, summary="Areas assigned to me (Admin may pass employee_id)")
def my_areas(employee_id: int | None = None, db: Session = Db, user: User = Me) -> MyAreasOut:
    return TourPlanService(db).my_areas(user, employee_id)


@router.get("/me/reviewer", response_model=ReviewerOut, summary="Who approves my plan / Working With choice")
def my_reviewer(db: Session = Db, user: User = Me) -> ReviewerOut:
    return TourPlanService(db).reviewer(user)


@router.get("/me/{year}/{month}", response_model=PlanOut, summary="My plan for a month (empty shell if none yet)")
def get_my_plan(year: int, month: int = Path(..., ge=1, le=12), db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).get_my_plan(user, year, month)


@router.put("/me/{year}/{month}", response_model=PlanOut, summary="Save my monthly plan as a draft")
def save_my_plan(
    payload: PlanSave, year: int, month: int = Path(..., ge=1, le=12), db: Session = Db, user: User = Me
) -> PlanOut:
    return TourPlanService(db).save_my_plan(user, year, month, payload)


@router.post("/me/{year}/{month}/submit", response_model=PlanOut, summary="Submit my monthly plan for approval")
def submit_my_plan(year: int, month: int = Path(..., ge=1, le=12), db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).submit_my_plan(user, year, month)


@router.get("/without-plan", response_model=list[TourPlanPersonRef], summary="Employees with no submitted plan for a month")
def without_plan(
    year: int = Query(..., ge=2020, le=2100), month: int = Query(..., ge=1, le=12),
    db: Session = Db, user: User = Me,
) -> list[TourPlanPersonRef]:
    return TourPlanService(db).employees_without_plan(user, year, month)


@router.post("/area-requests", response_model=AreaRequestOut, status_code=201, summary="Request a new working area")
def create_area_request(payload: AreaRequestCreate, db: Session = Db, user: User = Me) -> AreaRequestOut:
    return TourPlanService(db).create_area_request(user, payload)


@router.get("/area-requests", response_model=list[AreaRequestOut], summary="New-area requests (scoped by role)")
def list_area_requests(
    status: str | None = None, year: int | None = None, month: int | None = Query(None, ge=1, le=12),
    employee_id: int | None = None, skip: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
    db: Session = Db, user: User = Me,
) -> list[AreaRequestOut]:
    return TourPlanService(db).list_area_requests(
        user, status_filter=status, year=year, month=month, employee_id=employee_id, skip=skip, limit=limit)


@router.post("/area-requests/{request_id}/withdraw", response_model=AreaRequestOut, summary="Withdraw my pending request")
def withdraw_area_request(request_id: int, db: Session = Db, user: User = Me) -> AreaRequestOut:
    return TourPlanService(db).withdraw_area_request(user, request_id)


@router.post("/area-requests/{request_id}/decide", response_model=AreaRequestOut, summary="Decide a new-area request (Admin)")
def decide_area_request(request_id: int, payload: AreaRequestDecision, db: Session = Db, user: User = Me) -> AreaRequestOut:
    return TourPlanService(db).decide_area_request(user, request_id, payload)


@router.post("/entries/{entry_id}/change-requests", response_model=ChangeRequestOut, status_code=201,
             summary="Ask to change an approved day's area (MR: their Manager decides)")
def create_change_request(entry_id: int, payload: ChangeRequestCreate, db: Session = Db, user: User = Me) -> ChangeRequestOut:
    return TourPlanService(db).create_change_request(user, entry_id, payload)


@router.get("/change-requests", response_model=list[ChangeRequestOut], summary="Area change requests (scoped by role)")
def list_change_requests(
    status: str | None = None, employee_id: int | None = None, skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500), db: Session = Db, user: User = Me,
) -> list[ChangeRequestOut]:
    return TourPlanService(db).list_change_requests(
        user, status_filter=status, employee_id=employee_id, skip=skip, limit=limit)


@router.post("/change-requests/{change_id}/decide", response_model=ChangeRequestOut, summary="Decide an area change (Admin, or the MR's current Manager)")
def decide_change_request(change_id: int, payload: ChangeRequestDecision, db: Session = Db, user: User = Me) -> ChangeRequestOut:
    return TourPlanService(db).decide_change_request(user, change_id, payload)


@router.get("/visit-rejections", response_model=list[VisitRejectionOut],
            summary="Visits refused by Tour Plan enforcement / customers without an area")
def visit_rejections(
    reason_code: str | None = None, employee_id: int | None = None, date_from: date | None = None,
    date_to: date | None = None, skip: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
    db: Session = Db, user: User = Me,
) -> list[VisitRejectionOut]:
    return TourPlanService(db).list_visit_rejections(
        user, reason_code=reason_code, employee_id=employee_id, date_from=date_from, date_to=date_to,
        skip=skip, limit=limit)


@router.get("", response_model=PlanList, summary="Monthly plans. scope=mine | review | all (role-scoped)")
def list_plans(
    scope: str = Query("all", pattern="^(mine|review|all)$"), year: int | None = None,
    month: int | None = Query(None, ge=1, le=12), status: str | None = None, owner_role: str | None = None,
    employee_id: int | None = None, manager_id: int | None = None, search: str | None = None,
    area_id: int | None = None,
    skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200), db: Session = Db, user: User = Me,
) -> PlanList:
    return TourPlanService(db).list_plans(
        user, scope=scope, year=year, month=month, status_filter=status, owner_role=owner_role,
        employee_id=employee_id, manager_id=manager_id, search=search, skip=skip, limit=limit, area_id=area_id)


@router.get("/summary", response_model=PlanSummaryStats, summary="Dashboard counts (within the caller's visibility)")
def plan_summary(
    year: int | None = Query(None, ge=2020, le=2100), month: int | None = Query(None, ge=1, le=12),
    db: Session = Db, user: User = Me,
) -> PlanSummaryStats:
    return TourPlanService(db).summary(user, year, month)


@router.get("/history", response_model=PlanHistoryList, summary="History across all visible plans (read-only)")
def all_history(
    employee_id: int | None = None, action: str | None = None, year: int | None = Query(None, ge=2020, le=2100),
    month: int | None = Query(None, ge=1, le=12), skip: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
    db: Session = Db, user: User = Me,
) -> PlanHistoryList:
    return TourPlanService(db).all_history(user, employee_id=employee_id, action=action, year=year, month=month,
                                           skip=skip, limit=limit)


@router.get("/me/{year}/{month}/prefill", response_model=PrefillOut,
            summary="Suggested holidays, weekly offs, approved leave and meetings for my month (saves nothing)")
def my_prefill(year: int, month: int = Path(..., ge=1, le=12), db: Session = Db, user: User = Me) -> PrefillOut:
    return TourPlanService(db).prefill(user, year, month)


@router.get("/admin/{employee_id}/{year}/{month}/prefill", response_model=PrefillOut,
            summary="Admin: suggested non-working days of an employee's month (saves nothing)")
def admin_prefill(employee_id: int, year: int, month: int = Path(..., ge=1, le=12), db: Session = Db,
                  user: User = Me) -> PrefillOut:
    return TourPlanService(db).prefill(user, year, month, employee_id)


@router.post("/admin/{employee_id}/{year}/{month}/cutoff-override", response_model=PlanOut,
             summary="Admin: allow a plan to be submitted after the submission deadline (reason required)")
def admin_cutoff_override(employee_id: int, year: int, payload: CutoffOverride, month: int = Path(..., ge=1, le=12),
                          db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).override_cutoff(user, employee_id, year, month, payload)


@router.get("/admin/{employee_id}/{year}/{month}", response_model=PlanOut,
            summary="Admin: an employee's plan for a month (empty shell if none yet)")
def admin_get_plan(employee_id: int, year: int, month: int = Path(..., ge=1, le=12), db: Session = Db,
                   user: User = Me) -> PlanOut:
    return TourPlanService(db).admin_get_plan(user, employee_id, year, month)


@router.put("/admin/{employee_id}/{year}/{month}", response_model=PlanOut,
            summary="Admin: create / edit an employee's plan on their behalf")
def admin_save_plan(employee_id: int, year: int, payload: PlanSave, month: int = Path(..., ge=1, le=12),
                    db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).admin_save_plan(user, employee_id, year, month, payload)


@router.post("/admin/{employee_id}/{year}/{month}/submit", response_model=PlanOut,
             summary="Admin: submit an employee's plan on their behalf")
def admin_submit_plan(employee_id: int, year: int, month: int = Path(..., ge=1, le=12), db: Session = Db,
                      user: User = Me) -> PlanOut:
    return TourPlanService(db).admin_submit_plan(user, employee_id, year, month)


@router.get("/{plan_id}", response_model=PlanOut, summary="One monthly plan with its dates")
def get_plan(plan_id: int, db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).get_plan(user, plan_id)


@router.get("/{plan_id}/history", response_model=list[HistoryOut], summary="Complete approval / change history")
def plan_history(plan_id: int, db: Session = Db, user: User = Me) -> list[HistoryOut]:
    return TourPlanService(db).history(user, plan_id)


@router.post("/{plan_id}/approve", response_model=PlanOut, summary="Approve a submitted plan (own team's MR / Admin for Manager)")
def approve_plan(plan_id: int, payload: TourPlanDecision | None = None, db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).approve_plan(user, plan_id, payload.remarks if payload else None)


@router.post("/{plan_id}/return", response_model=PlanOut, summary="Return a submitted plan for correction (reason required)")
def return_plan(plan_id: int, payload: TourPlanReason, db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).return_plan(user, plan_id, payload.remarks)


@router.post("/{plan_id}/reopen", response_model=PlanOut, summary="Admin: reopen an approved / rejected / returned plan")
def reopen_plan(plan_id: int, payload: TourPlanReason, db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).reopen_plan(user, plan_id, payload.remarks)


@router.post("/{plan_id}/reject", response_model=PlanOut, summary="Reject a submitted plan (reason required)")
def reject_plan(plan_id: int, payload: TourPlanDecision, db: Session = Db, user: User = Me) -> PlanOut:
    return TourPlanService(db).reject_plan(user, plan_id, payload.remarks)
