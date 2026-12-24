"""Task assignment workflow: who may assign to whom, who may see a task, and every status transition.

Roles (enforced here, behind the RBAC allow-list in ``core/rbac.py``):
* Admin assigns to any active employee, or to every active MR of chosen Managers; sees, edits, cancels and
  reopens any task; reviews any submitted task.
* Manager assigns only to MRs currently assigned to them (``manager_mr_assignments`` open links); sees tasks
  assigned to or created by them and tasks of their current team; reviews tasks they created. No edit/cancel.
* MR sees and works only on tasks assigned to them; cannot assign.
* The assignee starts the task, records progress and submits it; only the reviewer (creator or an Admin)
  completes it. A rejection needs a reason and sends the task back as REOPENED.

Every event is written to ``task_history``. A task that cannot be seen answers 404 (ids cannot be probed).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.core.timezone import ist_today, to_ist
from app.core.visibility import (
    ADMIN_CODES,
    active_team_mr_ids,
    is_in_team_subtree,
    team_subtree_ids,
)
from app.modules.audit.service import AuditService
from app.modules.notifications.events import notify_once, task_progress
from app.modules.notifications.recipients import admin_ids
from app.modules.tasks.models import (
    ASSIGNED,
    CANCELLED,
    CLOSED_STATUSES,
    COMPLETED,
    IN_PROGRESS,
    LEGACY_PENDING,
    OPEN_STATUSES,
    PRIORITIES,
    REOPENED,
    SUBMITTED,
    Task,
    TaskComment,
)
from app.modules.tasks.repository import TaskRepository
from app.modules.tasks.schemas import (
    AssignableEmployee,
    TaskCommentCreate,
    TaskCommentResponse,
    TaskCreate,
    TaskCreateResponse,
    TaskHistoryResponse,
    TaskProgressUpdate,
    TaskReason,
    TaskResponse,
    TaskReview,
    TaskSubmit,
    TaskSummaryResponse,
    TaskUpdate,
)
from app.modules.users.models import ManagerMRAssignment, Role, User

NOTIFICATION_TYPE = "TASK"
STARTABLE = (ASSIGNED, LEGACY_PENDING, REOPENED)


def _role(user: User) -> str:
    return (user.role.code if user.role else "").upper()


def _is_admin(user: User) -> bool:
    return _role(user) in ADMIN_CODES


def _now_ist() -> tuple[date, time]:
    now = to_ist(datetime.utcnow())
    return now.date(), now.time().replace(microsecond=0)


def _err(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def _name(user: User | None) -> str | None:
    return (user.full_name or user.email) if user else None


class TaskService:
    """Service layer for the task assignment workflow."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = TaskRepository(db)

    # ------------------------------------------------------------------ visibility
    def _team(self, user: User) -> list[int] | None:
        """Everyone below the Manager (all levels) whose tasks they may SEE; ``None`` for anyone else.

        Assigning tasks still uses the direct team only (``active_team_mr_ids``)."""
        return team_subtree_ids(self.db, user.id) if _role(user) == "MANAGER" else None

    def _visible_query(self, user: User):
        return TaskRepository.visible(self.db.query(Task), user.id, self._team(user), is_admin=_is_admin(user))

    def _can_view(self, user: User, task: Task) -> bool:
        if _is_admin(user) or task.assigned_to_id == user.id:
            return True
        if _role(user) == "MANAGER":
            return task.created_by_id == user.id or is_in_team_subtree(self.db, user.id, task.assigned_to_id)
        return False

    def _get_visible(self, user: User, task_id: int) -> Task:
        task = self.repo.get_by_id(task_id)
        if task is None or not self._can_view(user, task):
            raise _err(status.HTTP_404_NOT_FOUND, f"Task with ID {task_id} not found.")
        return task

    def _is_reviewer(self, user: User, task: Task) -> bool:
        """The creator reviews (not their own work unless Admin); any Admin may review."""
        if _is_admin(user):
            return True
        return task.created_by_id == user.id and task.assigned_to_id != user.id

    # ------------------------------------------------------------------ response
    def _is_overdue(self, task: Task, today: date, now_t: time) -> bool:
        if task.status not in OPEN_STATUSES:
            return False
        if task.due_date < today:
            return True
        return task.due_date == today and task.due_time is not None and task.due_time < now_t

    def allowed_actions(self, user: User, task: Task) -> list[str]:
        acts: list[str] = []
        mine = task.assigned_to_id == user.id
        if mine and task.status in STARTABLE:
            acts.append("start")
        if mine and task.status == IN_PROGRESS:
            acts += ["progress", "submit"]
        if task.status == SUBMITTED and self._is_reviewer(user, task):
            acts += ["approve", "reject"]
        if _is_admin(user):
            if task.status not in CLOSED_STATUSES:
                acts += ["edit", "cancel"]
            else:
                acts.append("reopen")
        acts.append("comment")
        return acts

    def _to_response(self, user: User, task: Task, *, today: date | None = None, now_t: time | None = None) -> TaskResponse:
        if today is None or now_t is None:
            today, now_t = _now_ist()
        assignee = task.assigned_to
        comments = [
            TaskCommentResponse(id=c.id, task_id=c.task_id, user_id=c.user_id, user_name=_name(c.user),
                                message=c.message, created_at=c.created_at)
            for c in (task.comments or [])
        ]
        history = [
            TaskHistoryResponse(id=h.id, action=h.action, from_status=h.from_status, to_status=h.to_status,
                                note=h.note, progress_percent=h.progress_percent, actor_id=h.actor_id,
                                actor_name=_name(h.actor), created_at=h.created_at)
            for h in (task.history or [])
        ]
        return TaskResponse(
            id=task.id,
            group_uuid=task.group_uuid,
            title=task.title,
            description=task.description,
            instructions=task.instructions,
            start_date=task.start_date,
            due_date=task.due_date,
            due_time=task.due_time,
            priority=task.priority,
            status=ASSIGNED if task.status == LEGACY_PENDING else task.status,
            is_overdue=self._is_overdue(task, today, now_t),
            progress_percent=task.progress_percent,
            completion_note=task.completion_note,
            started_at=task.started_at,
            submitted_at=task.submitted_at,
            reviewed_at=task.reviewed_at,
            reviewed_by_id=task.reviewed_by_id,
            reviewed_by_name=_name(task.reviewed_by),
            completed_at=task.completed_at,
            cancelled_at=task.cancelled_at,
            cancel_reason=task.cancel_reason,
            assigned_to_id=task.assigned_to_id,
            assigned_to_name=_name(assignee),
            assigned_to_code=assignee.employee_code if assignee else None,
            assigned_to_role=_role(assignee) if assignee else None,
            created_by_id=task.created_by_id,
            created_by_name=_name(task.created_by),
            customer_type=task.customer_type,
            customer_id=task.customer_id,
            client_uuid=task.client_uuid,
            comments_count=len(comments),
            comments=comments,
            history=history,
            allowed_actions=self.allowed_actions(user, task),
            created_at=task.created_at,
            updated_at=task.updated_at,
        )

    def _reload(self, user: User, task_id: int) -> TaskResponse:
        self.db.expire_all()
        return self._to_response(user, self.repo.get_by_id(task_id))  # type: ignore[arg-type]

    # ------------------------------------------------------------------ reads
    def list_tasks(
        self,
        user: User,
        *,
        view: str | None = None,
        status_filter: str | None = None,
        priority: str | None = None,
        due_date: date | None = None,
        due_from: date | None = None,
        due_to: date | None = None,
        overdue_only: bool = False,
        today_only: bool = False,
        upcoming_only: bool = False,
        assignee_id: int | None = None,
        manager_id: int | None = None,
        role: str | None = None,
        group_uuid: str | None = None,
        awaiting_my_review: bool = False,
        search: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[TaskResponse]:
        """``view``: ``mine`` (assigned to me), ``assigned`` (tasks I oversee, not mine), or everything visible."""
        base = self._visible_query(user)
        v = (view or "").strip().lower()
        if v == "mine":
            base = base.filter(Task.assigned_to_id == user.id)
        elif v == "assigned":
            if _role(user) not in ("MANAGER", *ADMIN_CODES):
                return []
            base = base.filter(Task.assigned_to_id != user.id)
        if awaiting_my_review:
            base = base.filter(Task.status == SUBMITTED)
            if not _is_admin(user):
                base = base.filter(Task.created_by_id == user.id, Task.assigned_to_id != user.id)
        team_filter = None
        if manager_id is not None:
            # Admin: tasks of that Manager's whole team (a Manager may only name themselves)
            if not _is_admin(user) and manager_id != user.id:
                raise _err(status.HTTP_403_FORBIDDEN, "You can only filter by your own team.")
            team_filter = team_subtree_ids(self.db, manager_id)
        today, now_t = _now_ist()
        tasks = self.repo.list_tasks(
            base, today=today, now_time=now_t, status=status_filter, priority=priority, due_date=due_date,
            due_from=due_from, due_to=due_to, overdue_only=overdue_only, today_only=today_only,
            upcoming_only=upcoming_only, assignee_id=assignee_id, assignee_ids=team_filter, role=role,
            group_uuid=group_uuid, search=search, skip=skip, limit=limit,
        )
        return [self._to_response(user, t, today=today, now_t=now_t) for t in tasks]

    def get_task(self, user: User, task_id: int) -> TaskResponse:
        return self._to_response(user, self._get_visible(user, task_id))

    def get_summary(self, user: User, view: str | None = None) -> TaskSummaryResponse:
        base = self._visible_query(user)
        if (view or "").strip().lower() == "mine":
            base = base.filter(Task.assigned_to_id == user.id)
        reviewer = None if _is_admin(user) else (Task.created_by_id == user.id) & (Task.assigned_to_id != user.id)
        today, now_t = _now_ist()
        data = self.repo.summary(base, today=today, now_time=now_t,
                                 reviewer_filter=reviewer if reviewer is not None else (Task.id.isnot(None)))
        return TaskSummaryResponse(**data)

    def assignable_employees(
        self, user: User, *, role: str | None = None, manager_id: int | None = None, search: str | None = None
    ) -> list[AssignableEmployee]:
        """Who the caller may assign to: Admin any active employee; Manager their current active MRs; MR nobody."""
        if _is_admin(user):
            q = self.db.query(User).join(Role, Role.id == User.role_id).filter(
                User.is_active == True, User.is_deleted == False)  # noqa: E712
            if role:
                q = q.filter(Role.code == role.strip().upper())
            if manager_id is not None:
                q = q.filter(User.id.in_(active_team_mr_ids(self.db, manager_id) or [0]))
        elif _role(user) == "MANAGER":
            q = self.db.query(User).filter(
                User.id.in_(active_team_mr_ids(self.db, user.id) or [0]),
                User.is_active == True, User.is_deleted == False)  # noqa: E712
        else:
            return []
        if search:
            pat = f"%{search.strip()}%"
            q = q.filter((User.full_name.ilike(pat)) | (User.email.ilike(pat)) | (User.registration_code.ilike(pat)))
        users = q.order_by(User.full_name).limit(1000).all()
        managers = self._current_managers([u.id for u in users])
        return [
            AssignableEmployee(
                id=u.id, full_name=u.full_name, employee_code=u.employee_code, role=_role(u),
                manager_id=managers.get(u.id, (None, None))[0], manager_name=managers.get(u.id, (None, None))[1],
            )
            for u in users
        ]

    def _current_managers(self, mr_ids: list[int]) -> dict[int, tuple[int, str]]:
        if not mr_ids:
            return {}
        rows = (
            self.db.query(ManagerMRAssignment.mr_id, User.id, User.full_name)
            .join(User, User.id == ManagerMRAssignment.manager_id)
            .filter(
                ManagerMRAssignment.mr_id.in_(mr_ids),
                ManagerMRAssignment.is_active == True,  # noqa: E712
                ManagerMRAssignment.is_deleted == False,  # noqa: E712
                ManagerMRAssignment.unassigned_at.is_(None),
            )
            .all()
        )
        return {mr: (mid, name) for mr, mid, name in rows}

    # ------------------------------------------------------------------ create
    def _resolve_assignees(self, user: User, payload: TaskCreate) -> list[User]:
        ids: list[int] = list(dict.fromkeys([*payload.assignee_ids, *([payload.assigned_to_id] if payload.assigned_to_id else [])]))
        admin = _is_admin(user)
        if payload.team_manager_ids:
            for mid in dict.fromkeys(payload.team_manager_ids):
                if not admin and mid != user.id:
                    raise _err(status.HTTP_403_FORBIDDEN, "You can assign tasks only to your own team.")
                ids += [i for i in active_team_mr_ids(self.db, mid) if i not in ids]
        if not ids:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose at least one employee to assign the task to.")
        found = {u.id: u for u in self.db.query(User).filter(User.id.in_(ids)).all()}
        team = set(active_team_mr_ids(self.db, user.id)) if not admin else set()
        assignees: list[User] = []
        for i in ids:
            u = found.get(i)
            if u is None or not u.is_active or u.is_deleted:
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Employee #{i} does not exist or is not active.")
            if not admin and i not in team:
                # Never reveal anything about employees outside the Manager's team
                raise _err(status.HTTP_403_FORBIDDEN,
                           f"Employee #{i} is not one of your assigned MRs. You can assign tasks only to your own team.")
            assignees.append(u)
        return assignees

    def create_task(self, user: User, payload: TaskCreate) -> TaskCreateResponse:
        if not (_is_admin(user) or _role(user) == "MANAGER"):
            raise _err(status.HTTP_403_FORBIDDEN, "You cannot assign tasks.")
        if payload.client_uuid:
            existing = self.repo.get_by_client_uuid(payload.client_uuid, user.id)
            if existing is not None:  # a retry of the same request: return what it created
                rows = self.repo.group(existing.group_uuid) if existing.group_uuid else [existing]
                return TaskCreateResponse(group_uuid=existing.group_uuid or "", created_count=len(rows),
                                          tasks=[self._to_response(user, t) for t in rows])
        priority = payload.priority.strip().upper()
        if priority not in PRIORITIES:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Priority must be LOW, MEDIUM, HIGH or URGENT.")
        today = ist_today()
        if payload.due_date < today:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The due date cannot be in the past.")
        if payload.start_date and payload.start_date > payload.due_date:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The start date cannot be after the due date.")
        assignees = self._resolve_assignees(user, payload)

        group = str(uuid.uuid4())
        now = datetime.utcnow()
        created: list[Task] = []
        for n, a in enumerate(assignees):
            task = Task(
                title=payload.title.strip(),
                description=(payload.description or "").strip() or None,
                instructions=(payload.instructions or "").strip() or None,
                priority=priority,
                start_date=payload.start_date,
                due_date=payload.due_date,
                due_time=payload.due_time,
                status=ASSIGNED,
                assigned_to_id=a.id,
                created_by_id=user.id,
                group_uuid=group,
                customer_type=payload.customer_type.upper() if payload.customer_type else None,
                customer_id=payload.customer_id,
                client_uuid=payload.client_uuid if n == 0 else None,
                created_at=now,
                updated_at=now,
            )
            self.db.add(task)
            self.db.flush()
            self.repo.add_history(task, user.id, "CREATED", to_status=ASSIGNED,
                                  note=f"Assigned to {a.full_name} by {user.full_name}", at=now)
            created.append(task)

        due = f"{payload.due_date:%d %b %Y}" + (f" {payload.due_time:%I:%M %p}" if payload.due_time else "")
        for task, a in zip(created, assignees, strict=True):
            if a.id == user.id:
                continue
            notify_once(self.db, [a.id], notification_type=NOTIFICATION_TYPE, title=f"New task: {task.title}",
                        body=f"{user.full_name} assigned you a {priority.lower()} priority task due {due}.",
                        reference_id=f"task:{task.id}:ASSIGNED")
        AuditService.record(
            self.db, user_id=user.id, module="TASKS", action="CREATE", entity_type="Task",
            entity_id=group, channel="API",
            summary=f"{user.full_name} assigned '{payload.title.strip()}' to {len(assignees)} employee(s)",
            after={"assignee_ids": [a.id for a in assignees], "task_ids": [t.id for t in created]},
        )
        self.db.commit()
        rows = self.repo.group(group)
        return TaskCreateResponse(group_uuid=group, created_count=len(rows),
                                  tasks=[self._to_response(user, t) for t in rows])

    # ------------------------------------------------------------------ assignee actions
    def _own_task(self, user: User, task_id: int) -> Task:
        task = self._get_visible(user, task_id)
        if task.assigned_to_id != user.id:
            raise _err(status.HTTP_403_FORBIDDEN, "Only the employee this task is assigned to can do this.")
        return task

    def _locked(self, task_id: int) -> Task:
        """Re-read the row with a lock so two parallel actions cannot both apply."""
        return self.db.query(Task).filter(Task.id == task_id).with_for_update().one()

    def start(self, user: User, task_id: int) -> TaskResponse:
        self._own_task(user, task_id)
        task = self._locked(task_id)
        if task.status not in STARTABLE:
            raise _err(status.HTTP_409_CONFLICT, f"This task is {task.status.lower().replace('_', ' ')} and cannot be started.")
        before = task.status
        task.status = IN_PROGRESS
        task.started_at = task.started_at or datetime.utcnow()
        self.repo.add_history(task, user.id, "STARTED", from_status=before, to_status=IN_PROGRESS)
        task_progress(self.db, task.id, task.title, task.created_by_id, f"{user.full_name} started the task.", user)
        self.db.commit()
        return self._reload(user, task_id)

    def progress(self, user: User, task_id: int, payload: TaskProgressUpdate) -> TaskResponse:
        self._own_task(user, task_id)
        task = self._locked(task_id)
        if task.status != IN_PROGRESS:
            raise _err(status.HTTP_409_CONFLICT, "Start the task before recording progress.")
        if payload.progress_percent is not None:
            task.progress_percent = payload.progress_percent
        self.repo.add_history(task, user.id, "PROGRESS", from_status=IN_PROGRESS, to_status=IN_PROGRESS,
                              note=payload.note.strip(), progress_percent=payload.progress_percent)
        percent = f" ({payload.progress_percent}%)" if payload.progress_percent is not None else ""
        task_progress(self.db, task.id, task.title, task.created_by_id,
                      f"{user.full_name} updated the progress{percent}: {payload.note.strip()}", user)
        self.db.commit()
        return self._reload(user, task_id)

    def submit(self, user: User, task_id: int, payload: TaskSubmit) -> TaskResponse:
        self._own_task(user, task_id)
        task = self._locked(task_id)
        if task.status != IN_PROGRESS:
            raise _err(status.HTTP_409_CONFLICT, "Only a task in progress can be submitted for completion.")
        self._do_submit(user, task, payload.completion_note.strip())
        self.db.commit()
        return self._reload(user, task_id)

    def _do_submit(self, user: User, task: Task, note: str) -> None:
        task.status = SUBMITTED
        task.submitted_at = datetime.utcnow()
        task.submission_count = (task.submission_count or 0) + 1
        task.completion_note = note
        self.repo.add_history(task, user.id, "SUBMITTED", from_status=IN_PROGRESS, to_status=SUBMITTED, note=note)
        reviewers = self._reviewer_ids(task)
        notify_once(self.db, reviewers, notification_type=NOTIFICATION_TYPE,
                    title=f"Task submitted for review: {task.title}",
                    body=f"{user.full_name} submitted the task as completed. Please review it.",
                    reference_id=f"task:{task.id}:SUBMITTED:{task.submission_count}")

    def _reviewer_ids(self, task: Task) -> list[int]:
        """Notify the creator; when the creator is the assignee (or unknown), the Admins."""
        if task.created_by_id and task.created_by_id != task.assigned_to_id:
            return [task.created_by_id]
        return [a for a in admin_ids(self.db) if a != task.assigned_to_id]

    def legacy_complete(self, user: User, task_id: int) -> TaskResponse:
        """Old app versions' "mark done": it now submits the task for review (it never completes it directly)."""
        self._own_task(user, task_id)
        task = self._locked(task_id)
        if task.status in STARTABLE:
            before = task.status
            task.status = IN_PROGRESS
            task.started_at = task.started_at or datetime.utcnow()
            self.repo.add_history(task, user.id, "STARTED", from_status=before, to_status=IN_PROGRESS)
        if task.status == IN_PROGRESS:
            self._do_submit(user, task, "Marked as done in the app.")
            self.db.commit()
        return self._reload(user, task_id)

    # ------------------------------------------------------------------ reviewer / admin actions
    def review(self, user: User, task_id: int, payload: TaskReview) -> TaskResponse:
        task = self._get_visible(user, task_id)
        if not self._is_reviewer(user, task):
            raise _err(status.HTTP_403_FORBIDDEN, "Only the person who assigned this task, or an Admin, can review it.")
        decision = payload.decision.strip().upper()
        if decision not in ("APPROVED", "REJECTED"):
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Decision must be APPROVED or REJECTED.")
        reason = (payload.reason or "").strip()
        if decision == "REJECTED" and len(reason) < 3:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "A reason is required when rejecting a task.")
        task = self._locked(task_id)
        if task.status != SUBMITTED:
            raise _err(status.HTTP_409_CONFLICT, "This task is not waiting for review.")
        now = datetime.utcnow()
        task.reviewed_at, task.reviewed_by_id = now, user.id
        n = task.submission_count or 1
        if decision == "APPROVED":
            task.status, task.completed_at, task.progress_percent = COMPLETED, now, 100
            self.repo.add_history(task, user.id, "APPROVED", from_status=SUBMITTED, to_status=COMPLETED,
                                  note=reason or None, at=now)
            title, body = f"Task completed: {task.title}", f"{user.full_name} approved your task as completed."
        else:
            task.status = REOPENED
            self.repo.add_history(task, user.id, "REJECTED", from_status=SUBMITTED, to_status=REOPENED,
                                  note=reason, at=now)
            title, body = f"Task reopened: {task.title}", f"{user.full_name} sent the task back: {reason}"
        notify_once(self.db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE, title=title, body=body,
                    reference_id=f"task:{task.id}:{decision}:{n}")
        self.db.commit()
        return self._reload(user, task_id)

    def _admin_only(self, user: User) -> None:
        if not _is_admin(user):
            raise _err(status.HTTP_403_FORBIDDEN, "Only an Admin can change a task after it has been assigned.")

    def update_task(self, user: User, task_id: int, payload: TaskUpdate) -> TaskResponse:
        self._admin_only(user)
        self._get_visible(user, task_id)
        task = self._locked(task_id)
        if task.status in CLOSED_STATUSES:
            raise _err(status.HTTP_409_CONFLICT, f"A {task.status.lower()} task cannot be edited. Reopen it first.")
        changes: list[str] = []
        fields = payload.model_dump(exclude_unset=True)
        if "priority" in fields and fields["priority"] is not None:
            fields["priority"] = fields["priority"].strip().upper()
            if fields["priority"] not in PRIORITIES:
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "Priority must be LOW, MEDIUM, HIGH or URGENT.")
        for key in ("title", "description", "instructions", "priority", "start_date", "due_date", "due_time"):
            if key not in fields:
                continue
            value = fields[key].strip() if isinstance(fields[key], str) else fields[key]
            if key in ("description", "instructions"):
                value = value or None
            elif value is None and key in ("title", "priority", "due_date"):
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, f"The {key.replace('_', ' ')} cannot be empty.")
            if key == "title" and not value:
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The title cannot be empty.")
            if key == "due_date" and value < ist_today() and value != task.due_date:
                raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The due date cannot be in the past.")
            if getattr(task, key) != value:
                setattr(task, key, value)
                changes.append(key.replace("_", " "))
        if task.start_date and task.start_date > task.due_date:
            raise _err(status.HTTP_422_UNPROCESSABLE_ENTITY, "The start date cannot be after the due date.")
        if changes:
            task.updated_at = datetime.utcnow()
            self.repo.add_history(task, user.id, "EDITED", from_status=task.status, to_status=task.status,
                                  note="Changed: " + ", ".join(changes))
            notify_once(self.db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE,
                        title=f"Task updated: {task.title}", body=f"{user.full_name} changed the {', '.join(changes)}.",
                        reference_id=f"task:{task.id}:EDITED:{task.updated_at:%Y%m%d%H%M%S%f}")
            AuditService.record(self.db, user_id=user.id, module="TASKS", action="UPDATE", entity_type="Task",
                                entity_id=str(task.id), summary=f"Task #{task.id} edited: {', '.join(changes)}")
        self.db.commit()
        return self._reload(user, task_id)

    def cancel(self, user: User, task_id: int, payload: TaskReason) -> TaskResponse:
        self._admin_only(user)
        self._get_visible(user, task_id)
        task = self._locked(task_id)
        if task.status in CLOSED_STATUSES:
            raise _err(status.HTTP_409_CONFLICT, f"This task is already {task.status.lower()}.")
        before = task.status
        now = datetime.utcnow()
        task.status, task.cancelled_at, task.cancelled_by_id = CANCELLED, now, user.id
        task.cancel_reason = payload.reason.strip()
        self.repo.add_history(task, user.id, "CANCELLED", from_status=before, to_status=CANCELLED,
                              note=task.cancel_reason, at=now)
        notify_once(self.db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE,
                    title=f"Task cancelled: {task.title}", body=f"{user.full_name} cancelled the task: {task.cancel_reason}",
                    reference_id=f"task:{task.id}:CANCELLED:{now:%Y%m%d%H%M%S}")
        AuditService.record(self.db, user_id=user.id, module="TASKS", action="CANCEL", entity_type="Task",
                            entity_id=str(task.id), summary=f"Task #{task.id} cancelled: {task.cancel_reason}")
        self.db.commit()
        return self._reload(user, task_id)

    def reopen(self, user: User, task_id: int, payload: TaskReason) -> TaskResponse:
        self._admin_only(user)
        self._get_visible(user, task_id)
        task = self._locked(task_id)
        if task.status not in CLOSED_STATUSES:
            raise _err(status.HTTP_409_CONFLICT, "Only a completed or cancelled task can be reopened.")
        before = task.status
        now = datetime.utcnow()
        # Completion / cancellation facts stay in task_history; the live row is open again
        task.status, task.completed_at, task.cancelled_at = REOPENED, None, None
        self.repo.add_history(task, user.id, "REOPENED", from_status=before, to_status=REOPENED,
                              note=payload.reason.strip(), at=now)
        notify_once(self.db, [task.assigned_to_id], notification_type=NOTIFICATION_TYPE,
                    title=f"Task reopened: {task.title}", body=f"{user.full_name} reopened the task: {payload.reason.strip()}",
                    reference_id=f"task:{task.id}:REOPENED_BY_ADMIN:{now:%Y%m%d%H%M%S}")
        AuditService.record(self.db, user_id=user.id, module="TASKS", action="REOPEN", entity_type="Task",
                            entity_id=str(task.id), summary=f"Task #{task.id} reopened: {payload.reason.strip()}")
        self.db.commit()
        return self._reload(user, task_id)

    def add_comment(self, user: User, task_id: int, payload: TaskCommentCreate) -> TaskCommentResponse:
        task = self._get_visible(user, task_id)
        comment: TaskComment = self.repo.add_comment(task_id=task.id, user_id=user.id, message=payload.message)
        self.db.commit()
        self.db.refresh(comment)
        return TaskCommentResponse(id=comment.id, task_id=comment.task_id, user_id=comment.user_id,
                                   user_name=_name(comment.user), message=comment.message,
                                   created_at=comment.created_at)


__all__ = ["TaskService"]
