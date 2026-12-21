"""Database access for tasks: scoped listing, overdue logic and summaries."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time

from sqlalchemy import and_, false, or_
from sqlalchemy.orm import Query, Session, joinedload, selectinload

from app.modules.tasks.models import (
    ASSIGNED,
    CANCELLED,
    COMPLETED,
    IN_PROGRESS,
    LEGACY_PENDING,
    OPEN_STATUSES,
    REOPENED,
    SUBMITTED,
    Task,
    TaskComment,
    TaskHistory,
)
from app.modules.users.models import Role, User

PENDING_STATUSES = (ASSIGNED, LEGACY_PENDING, REOPENED)  # "Pending" tab: not started yet (or sent back)


def overdue_clause(today: date, now_time: time):
    """Open tasks whose due date (and optional due time, IST) has passed. Submitted/closed tasks never count."""
    return and_(
        Task.status.in_(OPEN_STATUSES),
        or_(
            Task.due_date < today,
            and_(Task.due_date == today, Task.due_time.isnot(None), Task.due_time < now_time),
        ),
    )


class TaskRepository:
    """Repository handling task queries. The caller's visibility is applied by ``visible`` (see the service)."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _loaded(self) -> Query:
        return self.db.query(Task).options(
            joinedload(Task.assigned_to),
            joinedload(Task.created_by),
            joinedload(Task.reviewed_by),
            selectinload(Task.comments).joinedload(TaskComment.user),
            selectinload(Task.history).joinedload(TaskHistory.actor),
        )

    def get_by_id(self, task_id: int) -> Task | None:
        return self._loaded().filter(Task.id == task_id).first()

    def get_by_client_uuid(self, client_uuid: str, creator_id: int) -> Task | None:
        """The caller's own task by mobile client UUID (idempotent creation)."""
        return (
            self.db.query(Task)
            .filter(Task.client_uuid == client_uuid, Task.created_by_id == creator_id)
            .first()
        )

    def group(self, group_uuid: str) -> list[Task]:
        return self._loaded().filter(Task.group_uuid == group_uuid).order_by(Task.id).all()

    @staticmethod
    def visible(query: Query, user_id: int, team_ids: Sequence[int] | None, *, is_admin: bool) -> Query:
        """Admin: everything. Manager: assigned to / created by them, or assigned to an MR currently in their team.
        MR: only tasks assigned to them."""
        if is_admin:
            return query
        cond = [Task.assigned_to_id == user_id]
        if team_ids is not None:  # a Manager
            cond.append(Task.created_by_id == user_id)
            if team_ids:
                cond.append(Task.assigned_to_id.in_(list(team_ids)))
        return query.filter(or_(*cond))

    def list_tasks(
        self,
        base: Query,
        *,
        today: date,
        now_time: time,
        status: str | None = None,
        priority: str | None = None,
        due_date: date | None = None,
        due_from: date | None = None,
        due_to: date | None = None,
        overdue_only: bool = False,
        today_only: bool = False,
        upcoming_only: bool = False,
        assignee_id: int | None = None,
        assignee_ids: Sequence[int] | None = None,
        role: str | None = None,
        group_uuid: str | None = None,
        search: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[Task]:
        query = base.options(
            joinedload(Task.assigned_to),
            joinedload(Task.created_by),
            joinedload(Task.reviewed_by),
            selectinload(Task.comments).joinedload(TaskComment.user),
            selectinload(Task.history).joinedload(TaskHistory.actor),
        )
        if overdue_only:
            query = query.filter(overdue_clause(today, now_time))
        elif today_only:
            query = query.filter(Task.due_date == today)
        elif upcoming_only:
            query = query.filter(Task.due_date > today, Task.status.notin_((COMPLETED, CANCELLED)))

        if status:
            code = status.strip().upper()
            if code == "PENDING":
                query = query.filter(Task.status.in_(PENDING_STATUSES))
            elif code == "OPEN":
                query = query.filter(Task.status.in_((*OPEN_STATUSES, SUBMITTED)))
            else:
                query = query.filter(Task.status == code)
        if priority:
            query = query.filter(Task.priority == priority.strip().upper())
        if due_date:
            query = query.filter(Task.due_date == due_date)
        if due_from:
            query = query.filter(Task.due_date >= due_from)
        if due_to:
            query = query.filter(Task.due_date <= due_to)
        if assignee_id:
            query = query.filter(Task.assigned_to_id == assignee_id)
        if assignee_ids is not None:
            query = query.filter(Task.assigned_to_id.in_(list(assignee_ids))) if assignee_ids else query.filter(false())
        if role:
            role_users = self.db.query(User.id).join(Role, Role.id == User.role_id).filter(
                Role.code == role.strip().upper())
            query = query.filter(Task.assigned_to_id.in_(role_users))
        if group_uuid:
            query = query.filter(Task.group_uuid == group_uuid)
        if search:
            pat = f"%{search.strip()}%"
            query = query.filter(or_(Task.title.ilike(pat), Task.description.ilike(pat)))

        return (
            query.order_by(Task.due_date.asc(), Task.id.desc())
            .offset(skip)
            .limit(limit)
            .all()
        )

    def summary(self, base: Query, *, today: date, now_time: time, reviewer_filter=None) -> dict[str, int]:
        not_closed = Task.status.notin_((COMPLETED, CANCELLED))
        today_count = base.filter(Task.due_date == today, not_closed).count()
        upcoming_count = base.filter(Task.due_date > today, not_closed).count()
        overdue_count = base.filter(overdue_clause(today, now_time)).count()
        completed_count = base.filter(Task.status == COMPLETED).count()
        pending = base.filter(Task.status.in_(PENDING_STATUSES)).count()
        in_progress = base.filter(Task.status == IN_PROGRESS).count()
        submitted = base.filter(Task.status == SUBMITTED).count()
        awaiting = base.filter(Task.status == SUBMITTED, reviewer_filter).count() if reviewer_filter is not None else 0
        return {
            "today_count": today_count,
            "upcoming_count": upcoming_count,
            "overdue_count": overdue_count,
            "completed_count": completed_count,
            "total_active": pending + in_progress + submitted,
            "pending_count": pending,
            "in_progress_count": in_progress,
            "submitted_count": submitted,
            "awaiting_my_review_count": awaiting,
        }

    def add_history(
        self,
        task: Task,
        actor_id: int | None,
        action: str,
        *,
        from_status: str | None = None,
        to_status: str | None = None,
        note: str | None = None,
        progress_percent: int | None = None,
        at: datetime | None = None,
    ) -> TaskHistory:
        row = TaskHistory(
            task_id=task.id, actor_id=actor_id, action=action, from_status=from_status, to_status=to_status,
            note=note, progress_percent=progress_percent, created_at=at or datetime.utcnow(),
        )
        self.db.add(row)
        return row

    def add_comment(self, task_id: int, user_id: int, message: str) -> TaskComment:
        comment = TaskComment(task_id=task_id, user_id=user_id, message=message.strip(), created_at=datetime.utcnow())
        self.db.add(comment)
        self.db.flush()
        return comment
