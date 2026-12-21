"""Pydantic validation schemas for Tasks, Task Comments and the task workflow."""

from __future__ import annotations

from datetime import date, datetime, time

from pydantic import BaseModel, ConfigDict, Field


class TaskCommentCreate(BaseModel):
    """Payload to post a comment or chat message on a task."""

    message: str = Field(..., min_length=1, max_length=2000)


class TaskCommentResponse(BaseModel):
    """Task comment response item."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    user_id: int
    user_name: str | None = None
    message: str
    created_at: datetime


class TaskCreate(BaseModel):
    """Create and assign a task. One task row is created per assignee (they share a group id).

    ``assignee_ids`` and/or ``team_manager_ids`` (Admin only: every active MR of those Managers). The old single
    ``assigned_to_id`` is still accepted. A Manager may assign only to their own active MRs; an MR may not assign.
    """

    title: str = Field(..., min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    instructions: str | None = Field(default=None, max_length=4000, description="Additional instructions or remarks")
    priority: str = Field(default="MEDIUM", description="LOW, MEDIUM, HIGH, URGENT")
    start_date: date | None = None
    due_date: date
    due_time: time | None = Field(default=None, description="Optional IST time on the due date")
    assignee_ids: list[int] = Field(default_factory=list, max_length=500)
    team_manager_ids: list[int] = Field(default_factory=list, max_length=100)
    assigned_to_id: int | None = Field(default=None, description="Deprecated: use assignee_ids")
    customer_type: str | None = None
    customer_id: int | None = None
    client_uuid: str | None = None


class TaskUpdate(BaseModel):
    """Admin edit of an open task's details. Status changes use the workflow actions, not this."""

    title: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    instructions: str | None = Field(default=None, max_length=4000)
    priority: str | None = None
    start_date: date | None = None
    due_date: date | None = None
    due_time: time | None = None


class TaskProgressUpdate(BaseModel):
    """Assignee's progress remark while working on the task."""

    note: str = Field(..., min_length=1, max_length=2000)
    progress_percent: int | None = Field(default=None, ge=0, le=100)


class TaskSubmit(BaseModel):
    """Assignee submits the task for completion review."""

    completion_note: str = Field(..., min_length=2, max_length=4000)


class TaskReview(BaseModel):
    """Reviewer's decision on a submitted task. A rejection needs a reason."""

    decision: str = Field(..., description="APPROVED or REJECTED")
    reason: str | None = Field(default=None, max_length=2000)


class TaskReason(BaseModel):
    """Reason for cancelling or reopening a task (required)."""

    reason: str = Field(..., min_length=3, max_length=2000)


class TaskHistoryResponse(BaseModel):
    """One event in a task's history."""

    id: int
    action: str
    from_status: str | None = None
    to_status: str | None = None
    note: str | None = None
    progress_percent: int | None = None
    actor_id: int | None = None
    actor_name: str | None = None
    created_at: datetime


class TaskResponse(BaseModel):
    """Full task record response."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    group_uuid: str | None = None
    title: str
    description: str | None = None
    instructions: str | None = None
    start_date: date | None = None
    due_date: date
    due_time: time | None = None
    priority: str
    status: str
    is_overdue: bool = False
    progress_percent: int | None = None
    completion_note: str | None = None
    started_at: datetime | None = None
    submitted_at: datetime | None = None
    reviewed_at: datetime | None = None
    reviewed_by_id: int | None = None
    reviewed_by_name: str | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None
    assigned_to_id: int
    assigned_to_name: str | None = None
    assigned_to_code: str | None = None
    assigned_to_role: str | None = None
    created_by_id: int | None = None
    created_by_name: str | None = None
    customer_type: str | None = None
    customer_id: int | None = None
    client_uuid: str | None = None
    comments_count: int = 0
    comments: list[TaskCommentResponse] = []
    history: list[TaskHistoryResponse] = []
    allowed_actions: list[str] = Field(
        default_factory=list,
        description="What the caller may do now: start, progress, submit, approve, reject, edit, cancel, reopen, comment",
    )
    created_at: datetime
    updated_at: datetime


class TaskCreateResponse(BaseModel):
    """The task rows created by one assignment (one per assignee)."""

    group_uuid: str
    created_count: int
    tasks: list[TaskResponse]


class AssignableEmployee(BaseModel):
    """An employee the caller may assign a task to."""

    id: int
    full_name: str
    employee_code: str | None = None
    role: str
    manager_id: int | None = None
    manager_name: str | None = None


class TaskSummaryResponse(BaseModel):
    """Task counts by state for dashboard & tab badges (within the caller's view)."""

    model_config = ConfigDict(from_attributes=True)

    today_count: int = 0
    upcoming_count: int = 0
    overdue_count: int = 0
    completed_count: int = 0
    total_active: int = 0
    pending_count: int = 0
    in_progress_count: int = 0
    submitted_count: int = 0
    awaiting_my_review_count: int = 0
