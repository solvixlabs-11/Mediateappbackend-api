"""Automatic before/after audit trail for edits and soft-deletes of key master records.

A SQLAlchemy ``before_flush`` hook records, for every modified Doctor / Hospital / Chemist / Stockist /
Territory row, who changed it (``updated_by``), the previous and the new values, and whether the change was
a soft delete. Because it hooks the ORM, no write path (including future ones) can skip the audit trail.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.modules.audit.service import AuditService
from app.modules.customers.models import Chemist, Doctor, Hospital, Stockist
from app.modules.territories.models import Territory

AUDITED_MODELS: tuple[type, ...] = (Doctor, Hospital, Chemist, Stockist, Territory)
_IGNORED = {"updated_at", "updated_by", "row_version"}
_INFO_KEY = "_audit_in_hook"


def _changes(obj: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    for attr in inspect(obj).mapper.column_attrs:
        if attr.key in _IGNORED:
            continue
        hist = inspect(obj).attrs[attr.key].history
        if hist.has_changes() and hist.deleted is not None:
            old = hist.deleted[0] if hist.deleted else None
            new = hist.added[0] if hist.added else None
            before[attr.key] = None if old is None else str(old)
            after[attr.key] = None if new is None else str(new)
    return before, after


def _on_before_flush(session: Session, flush_context: Any, instances: Any) -> None:
    if session.info.get(_INFO_KEY):
        return
    session.info[_INFO_KEY] = True
    try:
        for obj in list(session.dirty):
            if not isinstance(obj, AUDITED_MODELS) or not session.is_modified(obj):
                continue
            before, after = _changes(obj)
            if not after:
                continue
            soft_deleted = after.get("is_deleted") == "True"
            AuditService.record(
                session,
                user_id=getattr(obj, "updated_by", None),
                module="MASTER_DATA",
                action="DELETE" if soft_deleted else "UPDATE",
                entity_type=type(obj).__name__,
                entity_id=str(getattr(obj, "id", "")),
                summary=f"{type(obj).__name__} #{getattr(obj, 'id', '')} {'soft-deleted' if soft_deleted else 'updated'}",
                before=before,
                after=after,
                flush=False,  # we are already inside a flush
            )
    finally:
        session.info[_INFO_KEY] = False


def register_audit_hooks() -> None:
    """Idempotent: attach the hook to every Session."""
    if not event.contains(Session, "before_flush", _on_before_flush):
        event.listen(Session, "before_flush", _on_before_flush)
