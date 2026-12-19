"""Which visits count in dashboards, summaries and reports.

A rejected or draft visit stays on record (the visit lists and the review screens still show it), and a soft-deleted
visit stays restorable, but none of them is ever counted as a call.
"""

from __future__ import annotations

from sqlalchemy import and_
from sqlalchemy.sql.elements import ColumnElement

from app.modules.dcr.models import DcrVisit

EXCLUDED_VISIT_STATUSES = ("DRAFT", "REJECTED")


def counted_visit() -> ColumnElement[bool]:
    """Filter for visits that count: not deleted, and not draft or rejected."""
    return and_(DcrVisit.deleted_at.is_(None), DcrVisit.status.notin_(EXCLUDED_VISIT_STATUSES))


def is_counted(visit: DcrVisit) -> bool:
    """The same rule for a visit already loaded."""
    return visit.deleted_at is None and visit.status not in EXCLUDED_VISIT_STATUSES
