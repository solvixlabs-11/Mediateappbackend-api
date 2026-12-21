"""Tasks REST API: assignment, the assignee/reviewer workflow and Admin controls.

Who may call which write is fixed in ``core/rbac.py``; who may act on which task is checked in the service.
There is no delete: Admin cancels instead, so history is never lost.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.db.session import get_db
from app.modules.tasks.schemas import (
    AssignableEmployee,
    TaskCommentCreate,
    TaskCommentResponse,
    TaskCreate,
    TaskCreateResponse,
    TaskProgressUpdate,
    TaskReason,
    TaskResponse,
    TaskReview,
    TaskSubmit,
    TaskSummaryResponse,
    TaskUpdate,
)
from app.modules.tasks.service import TaskService
from app.modules.users.models import User

router = APIRouter(prefix="/tasks", tags=["Tasks"])


@router.get("/summary", response_model=TaskSummaryResponse, summary="Task counters for badges and cards")
def get_task_summary(
    view: str | None = Query(None, description="mine = only tasks assigned to me; default = everything I can see"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskSummaryResponse:
    return TaskService(db).get_summary(current_user, view)


@router.get("", response_model=list[TaskResponse], summary="List tasks the caller can see, with filters")
def list_tasks(
    view: str | None = Query(None, description="mine | assigned (tasks I oversee, not mine) | all (default)"),
    status: str | None = Query(
        None, description="ASSIGNED, IN_PROGRESS, SUBMITTED, COMPLETED, REOPENED, CANCELLED, PENDING (not started), OPEN"
    ),
    priority: str | None = Query(None, description="LOW, MEDIUM, HIGH, URGENT"),
    due_date: date | None = Query(None),
    due_from: date | None = Query(None),
    due_to: date | None = Query(None),
    overdue_only: bool = Query(False),
    today_only: bool = Query(False),
    upcoming_only: bool = Query(False),
    assignee_id: int | None = Query(None, description="Employee the task is assigned to"),
    manager_id: int | None = Query(None, description="Tasks of this Manager's current team (Admin)"),
    role: str | None = Query(None, description="Assignee role code, e.g. MR or MANAGER"),
    group_uuid: str | None = Query(None, description="All rows of one multi-assignee task"),
    awaiting_my_review: bool = Query(False, description="Submitted tasks the caller may approve or reject"),
    search: str | None = Query(None),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[TaskResponse]:
    return TaskService(db).list_tasks(
        current_user, view=view, status_filter=status, priority=priority, due_date=due_date, due_from=due_from,
        due_to=due_to, overdue_only=overdue_only, today_only=today_only, upcoming_only=upcoming_only,
        assignee_id=assignee_id, manager_id=manager_id, role=role, group_uuid=group_uuid,
        awaiting_my_review=awaiting_my_review, search=search, skip=skip, limit=limit,
    )


@router.get(
    "/assignable-employees",
    response_model=list[AssignableEmployee],
    summary="Employees the caller may assign a task to (Admin: all active; Manager: own active MRs; MR: none)",
)
def assignable_employees(
    role: str | None = Query(None),
    manager_id: int | None = Query(None),
    search: str | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[AssignableEmployee]:
    return TaskService(db).assignable_employees(current_user, role=role, manager_id=manager_id, search=search)


@router.post("", response_model=TaskCreateResponse, status_code=status.HTTP_201_CREATED,
             summary="Create and assign a task (one row per assignee)")
def create_task(
    payload: TaskCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskCreateResponse:
    return TaskService(db).create_task(current_user, payload)


@router.get("/{task_id}", response_model=TaskResponse, summary="Task details, comments and history")
def get_task(task_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> TaskResponse:
    return TaskService(db).get_task(current_user, task_id)


@router.put("/{task_id}", response_model=TaskResponse, summary="Edit an open task's details (Admin)")
def update_task(
    task_id: int, payload: TaskUpdate, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> TaskResponse:
    return TaskService(db).update_task(current_user, task_id, payload)


@router.post("/{task_id}/start", response_model=TaskResponse, summary="Assignee starts the task")
def start_task(task_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> TaskResponse:
    return TaskService(db).start(current_user, task_id)


@router.post("/{task_id}/progress", response_model=TaskResponse, summary="Assignee records progress")
def task_progress(
    task_id: int, payload: TaskProgressUpdate, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskResponse:
    return TaskService(db).progress(current_user, task_id, payload)


@router.post("/{task_id}/submit", response_model=TaskResponse, summary="Assignee submits the task for review")
def submit_task(
    task_id: int, payload: TaskSubmit, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> TaskResponse:
    return TaskService(db).submit(current_user, task_id, payload)


@router.post("/{task_id}/review", response_model=TaskResponse,
             summary="Approve (complete) or reject (reopen, reason required) a submitted task")
def review_task(
    task_id: int, payload: TaskReview, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> TaskResponse:
    return TaskService(db).review(current_user, task_id, payload)


@router.post("/{task_id}/cancel", response_model=TaskResponse, summary="Cancel a task (Admin, reason required)")
def cancel_task(
    task_id: int, payload: TaskReason, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> TaskResponse:
    return TaskService(db).cancel(current_user, task_id, payload)


@router.post("/{task_id}/reopen", response_model=TaskResponse,
             summary="Reopen a completed or cancelled task (Admin, reason required)")
def reopen_task(
    task_id: int, payload: TaskReason, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
) -> TaskResponse:
    return TaskService(db).reopen(current_user, task_id, payload)


@router.post("/{task_id}/complete", response_model=TaskResponse, deprecated=True,
             summary="Older apps' 'mark done': submits the task for review (does not complete it)")
def legacy_complete(task_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)) -> TaskResponse:
    return TaskService(db).legacy_complete(current_user, task_id)


@router.post("/{task_id}/comments", response_model=TaskCommentResponse, status_code=status.HTTP_201_CREATED,
             summary="Post a comment on a task")
def add_task_comment(
    task_id: int, payload: TaskCommentCreate, db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TaskCommentResponse:
    return TaskService(db).add_comment(current_user, task_id, payload)
