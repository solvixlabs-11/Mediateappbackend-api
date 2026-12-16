"""Meeting Report: meetings created or organised by the people in the caller's scope."""

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.meetings.models import Meeting
from app.modules.meetings.types import MEETING_TYPES
from app.modules.reports.base import BaseReport
from app.modules.reports.engine.registry import ReportEngineRegistry
from app.modules.reports.schemas import ReportColumn
from app.modules.users.models import User

STATUSES = ["ALL", "DRAFT", "APPLIED", "APPROVED", "REJECTED", "COMPLETED"]
TYPE_LABELS = {t.value: t.label for t in MEETING_TYPES}
IST_OFFSET = timedelta(hours=5, minutes=30)


class MeetingReport(BaseReport):
    key = "meeting_report"
    title = "Meeting Report"
    group = "Plans & HR"
    description = "Meetings in the period with type, organiser, location and status (own, team or all by role)."
    landscape = True
    allowed_roles = ["ADMIN", "MANAGER", "MR"]
    extra_filters = frozenset({"status", "meeting_type"})
    footer = "Meetings created or organised by people in your scope, starting inside the period. Deleted meetings excluded."
    catalog = {
        "sort_order": 34,
        "filter_schema": {
            "fields": [
                {"name": "date_range", "label": "Date Range", "type": "date_range", "required": True},
                {"name": "employees", "label": "Employees", "type": "multi_select", "source": "employees",
                 "helper_text": "By default all are considered as selected"},
                {"name": "meeting_type", "label": "Meeting Type", "type": "select",
                 "options": ["ALL", *TYPE_LABELS.keys()], "default": "ALL"},
                {"name": "status", "label": "Status", "type": "select", "options": STATUSES, "default": "ALL"},
            ]
        },
    }

    def get_columns(self) -> list[ReportColumn]:
        return [
            ReportColumn(key="start", label="Start (IST)", type="string", align="center"),
            ReportColumn(key="end", label="End (IST)", type="string", align="center"),
            ReportColumn(key="meeting_type", label="Type", type="string"),
            ReportColumn(key="agenda", label="Agenda", type="string"),
            ReportColumn(key="organiser", label="Organiser", type="string"),
            ReportColumn(key="created_by", label="Created By", type="string"),
            ReportColumn(key="location", label="Location", type="string"),
            ReportColumn(key="status", label="Status", type="status", align="center"),
        ]

    def run_query(self, db: Session, filters: Any, user_ids: list[int] | None, start_utc: datetime | None, end_utc: datetime | None) -> list[dict[str, Any]]:
        f = filters if isinstance(filters, dict) else {}
        q = select(Meeting).where(Meeting.is_deleted == False)  # noqa: E712
        if user_ids is not None:
            ids = user_ids or [0]
            q = q.where(or_(Meeting.created_by_id.in_(ids), Meeting.organiser_id.in_(ids)))
        if start_utc and end_utc:
            # Meetings store India local wall-clock time (not UTC), so compare with IST bounds
            q = q.where(Meeting.start_date >= start_utc + IST_OFFSET, Meeting.start_date <= end_utc + IST_OFFSET)
        status = str(f.get("status") or "ALL").upper()
        if status != "ALL":
            q = q.where(Meeting.status == status)
        mtype = str(f.get("meeting_type") or "ALL").upper()
        if mtype != "ALL":
            q = q.where(Meeting.meeting_type == mtype)
        meetings = db.execute(q.order_by(Meeting.start_date.desc())).scalars().all()
        people = {
            u.id: u.full_name
            for u in db.execute(
                select(User).where(User.id.in_({m.organiser_id for m in meetings} | {m.created_by_id for m in meetings} or {0}))
            ).scalars()
        }
        return [
            {
                "start": m.start_date.strftime("%d-%b-%Y %I:%M %p") if m.start_date else "-",
                "end": m.end_date.strftime("%d-%b-%Y %I:%M %p") if m.end_date else "-",
                "meeting_type": TYPE_LABELS.get(m.meeting_type, m.meeting_type),
                "agenda": m.agenda,
                "organiser": people.get(m.organiser_id, "-"),
                "created_by": people.get(m.created_by_id, "-"),
                "location": m.location or "-",
                "status": m.status,
            }
            for m in meetings
        ]

    def calculate_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        by_status: dict[str, int] = {}
        for i in items:
            by_status[i["status"]] = by_status.get(i["status"], 0) + 1
        return {"total_meetings": len(items), **{f"status_{k.lower()}": v for k, v in sorted(by_status.items())}}


ReportEngineRegistry.register(MeetingReport)
