"""task_assignment_workflow

Revision ID: f2b3c4d5e6a7
Revises: e1a2b3c4d5f6
Create Date: 2026-12-22 12:00:00.000000

PREPARED. Tested only on throw-away SQLite databases. NOT applied to any real database until the owner runs it.

Additive only: nothing is dropped, renamed or retyped, and no task, comment or creator/assignee value changes.

1. ``tasks``: new NULLABLE columns for the assignment workflow - group_uuid, start_date, due_time, instructions,
   started_at, submitted_at, submission_count, completion_note, progress_percent, reviewed_at, reviewed_by_id,
   cancelled_at, cancelled_by_id, cancel_reason - plus FKs (reviewed_by_id, cancelled_by_id -> users.id) and
   indexes ix_tasks_group_uuid, ix_tasks_assignee_status, ix_tasks_creator_status.
2. New table ``task_history`` (append-only event log per task).
3. Data: tasks with the old status PENDING become ASSIGNED (same meaning: not started), and each existing task
   gets one CREATED history row carrying its original creator and creation time. On 2026-12-22 the live DB had
   1 task (PENDING) and 0 comments.

Every step checks first, so a partly applied run can be repeated. Downgrade removes the new table, indexes,
FKs and columns and turns ASSIGNED back into PENDING (other new statuses are left as they are).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2b3c4d5e6a7"
down_revision: str | Sequence[str] | None = "e1a2b3c4d5f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_COLUMNS = (
    ("group_uuid", sa.String(36)),
    ("start_date", sa.Date()),
    ("due_time", sa.Time()),
    ("instructions", sa.Text()),
    ("started_at", sa.DateTime()),
    ("submitted_at", sa.DateTime()),
    ("submission_count", sa.Integer()),
    ("completion_note", sa.Text()),
    ("progress_percent", sa.Integer()),
    ("reviewed_at", sa.DateTime()),
    ("reviewed_by_id", sa.BigInteger()),
    ("cancelled_at", sa.DateTime()),
    ("cancelled_by_id", sa.BigInteger()),
    ("cancel_reason", sa.Text()),
)
FKS = (("fk_tasks_reviewed_by_id_users", "reviewed_by_id"), ("fk_tasks_cancelled_by_id_users", "cancelled_by_id"))
INDEXES = (
    ("ix_tasks_group_uuid", ("group_uuid",)),
    ("ix_tasks_assignee_status", ("assigned_to_id", "status")),
    ("ix_tasks_creator_status", ("created_by_id", "status")),
)


def _insp():
    return sa.inspect(op.get_bind())


def _is_sqlite() -> bool:
    return op.get_bind().dialect.name == "sqlite"


def _columns(table: str) -> set[str]:
    return {c["name"] for c in _insp().get_columns(table)}


def _indexes(table: str) -> set[str]:
    return {ix["name"] for ix in _insp().get_indexes(table)}


def _fks(table: str) -> set[str]:
    return {fk["name"] for fk in _insp().get_foreign_keys(table) if fk.get("name")}


def upgrade() -> None:
    have = _columns("tasks")
    user_cols = {c["name"]: c["type"] for c in _insp().get_columns("users")}
    user_id_type = sa.BigInteger() if isinstance(user_cols["id"], sa.BigInteger) else sa.Integer()
    for name, type_ in NEW_COLUMNS:
        if name not in have:
            col_type = user_id_type if name.endswith("_by_id") else type_  # must match users.id for the FK
            op.add_column("tasks", sa.Column(name, col_type, nullable=True))
    if not _is_sqlite():  # SQLite cannot add a FK to an existing table; the column itself is enough there
        existing = _fks("tasks")
        for fk_name, col in FKS:
            if fk_name not in existing:
                op.create_foreign_key(fk_name, "tasks", "users", [col], ["id"])
    idx = _indexes("tasks")
    for name, cols in INDEXES:
        if name not in idx:
            op.create_index(name, "tasks", list(cols), unique=False)

    if "task_history" not in _insp().get_table_names():
        # same types as the referenced keys (SQL Server refuses a FK between INT and BIGINT)
        cols = {c["name"]: c["type"] for c in _insp().get_columns("tasks")}
        task_id_type = sa.BigInteger() if isinstance(cols["id"], sa.BigInteger) else sa.Integer()
        user_cols = {c["name"]: c["type"] for c in _insp().get_columns("users")}
        user_id_type = sa.BigInteger() if isinstance(user_cols["id"], sa.BigInteger) else sa.Integer()
        op.create_table(
            "task_history",
            sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
            sa.Column("task_id", task_id_type, sa.ForeignKey("tasks.id", name="fk_task_history_task_id_tasks"),
                      nullable=False),
            sa.Column("actor_id", user_id_type, sa.ForeignKey("users.id", name="fk_task_history_actor_id_users"),
                      nullable=True),
            sa.Column("action", sa.String(30), nullable=False),
            sa.Column("from_status", sa.String(50), nullable=True),
            sa.Column("to_status", sa.String(50), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("progress_percent", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    if "ix_task_history_task_id" not in _indexes("task_history"):
        op.create_index("ix_task_history_task_id", "task_history", ["task_id"], unique=False)

    bind = op.get_bind()
    # history first (it records the status the task was created with), then the status rename
    bind.execute(sa.text(
        "INSERT INTO task_history (task_id, actor_id, action, from_status, to_status, note, created_at) "
        "SELECT t.id, t.created_by_id, 'CREATED', NULL, 'ASSIGNED', 'Created before the task workflow', t.created_at "
        "FROM tasks t WHERE NOT EXISTS (SELECT 1 FROM task_history h WHERE h.task_id = t.id)"
    ))
    bind.execute(sa.text("UPDATE tasks SET status = 'ASSIGNED' WHERE status = 'PENDING'"))


def downgrade() -> None:
    op.get_bind().execute(sa.text("UPDATE tasks SET status = 'PENDING' WHERE status = 'ASSIGNED'"))
    if "task_history" in _insp().get_table_names():
        if "ix_task_history_task_id" in _indexes("task_history"):
            op.drop_index("ix_task_history_task_id", table_name="task_history")
        op.drop_table("task_history")
    idx = _indexes("tasks")
    for name, _cols in INDEXES:
        if name in idx:
            op.drop_index(name, table_name="tasks")
    if not _is_sqlite():
        existing = _fks("tasks")
        for fk_name, _col in FKS:
            if fk_name in existing:
                op.drop_constraint(fk_name, "tasks", type_="foreignkey")
    have = _columns("tasks")
    drop = [name for name, _t in NEW_COLUMNS if name in have]
    if drop:
        with op.batch_alter_table("tasks") as batch:
            for name in drop:
                batch.drop_column(name)
