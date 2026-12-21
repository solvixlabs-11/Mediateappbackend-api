"""Task, TaskComment and TaskHistory SQLAlchemy ORM models.

A task assigned to several employees is stored as one row per assignee (each with its own status and history);
the rows created together share ``group_uuid``. Columns added for the assignment workflow come from migration
``f2b3c4d5e6a7`` (all nullable, so older rows stay valid).
"""

from __future__ import annotations

from datetime import date, datetime, time

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.modules.users.models import User

# Workflow: ASSIGNED -> IN_PROGRESS -> SUBMITTED -> COMPLETED; a rejected submission goes to REOPENED (then
# IN_PROGRESS again); an Admin may CANCEL an open task or reopen a COMPLETED / CANCELLED one.
# "Overdue" is never stored: it is computed from the due date/time for tasks that are still open.
ASSIGNED = "ASSIGNED"
IN_PROGRESS = "IN_PROGRESS"
SUBMITTED = "SUBMITTED"
COMPLETED = "COMPLETED"
REOPENED = "REOPENED"
CANCELLED = "CANCELLED"
LEGACY_PENDING = "PENDING"  # status of tasks created before the workflow; treated like ASSIGNED
STATUSES = (ASSIGNED, IN_PROGRESS, SUBMITTED, COMPLETED, REOPENED, CANCELLED)
OPEN_STATUSES = (ASSIGNED, LEGACY_PENDING, IN_PROGRESS, REOPENED)  # waiting on the assignee
CLOSED_STATUSES = (COMPLETED, CANCELLED)
PRIORITIES = ("LOW", "MEDIUM", "HIGH", "URGENT")


class Task(Base):
    """One employee's copy of an assigned task."""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_assignee_status", "assigned_to_id", "status"),
        Index("ix_tasks_creator_status", "created_by_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    priority: Mapped[str] = mapped_column(String(50), default="MEDIUM", nullable=False)  # LOW..URGENT
    status: Mapped[str] = mapped_column(String(50), default=ASSIGNED, nullable=False, index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    assigned_to_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=False, index=True
    )
    created_by_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=True, index=True
    )

    customer_type: Mapped[str | None] = mapped_column(String(50), nullable=True)  # DOCTOR, CHEMIST, ...
    customer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    client_uuid: Mapped[str | None] = mapped_column(String(64), unique=True, index=True, nullable=True)

    # --- assignment workflow (migration f2b3c4d5e6a7) ---
    group_uuid: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_time: Mapped[time | None] = mapped_column(Time, nullable=True)  # IST wall-clock time on due_date
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submission_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reviewed_by_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancelled_by_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    cancel_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )

    # Relationships
    assigned_to: Mapped[User] = relationship("User", foreign_keys=[assigned_to_id])
    created_by: Mapped[User | None] = relationship("User", foreign_keys=[created_by_id])
    reviewed_by: Mapped[User | None] = relationship("User", foreign_keys=[reviewed_by_id])
    comments: Mapped[list[TaskComment]] = relationship(
        "TaskComment",
        back_populates="task",
        cascade="all, delete-orphan",
        order_by="TaskComment.created_at.asc()",
    )
    history: Mapped[list[TaskHistory]] = relationship(
        "TaskHistory",
        back_populates="task",
        order_by="TaskHistory.id.asc()",
    )


class TaskComment(Base):
    """In-app chat or comment entry attached to a specific task."""

    __tablename__ = "task_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    task_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="NO ACTION"), nullable=False, index=True
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="comments")
    user: Mapped[User] = relationship("User", foreign_keys=[user_id])


class TaskHistory(Base):
    """Append-only log of every task event (created, started, progress, submitted, approved, rejected, ...)."""

    __tablename__ = "task_history"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    task_id: Mapped[int] = mapped_column(Integer, ForeignKey("tasks.id"), nullable=False, index=True)
    actor_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(50), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    progress_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)

    task: Mapped[Task] = relationship("Task", back_populates="history")
    actor: Mapped[User | None] = relationship("User", foreign_keys=[actor_id])
