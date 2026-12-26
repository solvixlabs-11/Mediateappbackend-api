"""The one list of notification events: what each is called, whether it may be pushed, and what it opens.

An event is recognised from its ``reference_id`` (for example ``task:12:ASSIGNED``), so rows created before this
catalogue existed are described too and nothing has to be stored twice. To add an event: give it a reference format
here, then raise it from ``events.py``.

``push`` is the approved policy (2026-12-24). Nothing is pushed while the setting ``notifications.push_enabled`` is
OFF. A broadcast is pushed only when an Admin marked it important (``should_push``).

Lock-screen text is generic on purpose: names, reasons and customer details must never leave the server in a push.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

HIGH, NORMAL = "HIGH", "NORMAL"

# notification_type values
LEAVE, TOURPLAN, TASK, ATTENDANCE = "LEAVE", "TOURPLAN", "TASK", "ATTENDANCE"
VISIT, MEETING, CUSTOMER, SECURITY = "VISIT", "MEETING", "CUSTOMER", "SECURITY"
ANNOUNCEMENT = "ANNOUNCEMENT"

# Broadcast categories offered to senders (stored as the notification_type). The clients must not hard-code these.
BROADCAST_CATEGORIES: dict[str, str] = {
    ANNOUNCEMENT: "Announcement",
    "POLICY_CIRCULAR": "Policy circular",
    "URGENT_ALERT": "Urgent alert",
    "SYSTEM": "App and system maintenance",
}

# Lock-screen texts: subject -> (title, body)
_PUSH_TEXT: dict[str, tuple[str, str]] = {
    "LEAVE": ("Leave update", "Open MEDIATE360 to view."),
    "TOURPLAN": ("Tour Plan update", "Open MEDIATE360 to view."),
    "TASK": ("Task update", "Open MEDIATE360 to view."),
    "ATTENDANCE": ("Attendance reminder", "Open MEDIATE360 to mark your attendance."),
    "REVIEW": ("Review update", "Open MEDIATE360 to view."),
    "MEETING": ("Meeting update", "Open MEDIATE360 to view."),
    "BROADCAST": ("New announcement", "Open MEDIATE360 to read it."),
    "SECURITY": ("Security alert", "Open MEDIATE360 to review."),
    "OTHER": ("New update", "Open MEDIATE360 to view."),
}


@dataclass(frozen=True)
class EventSpec:
    key: str
    pattern: re.Pattern[str]
    subject: str  # which lock-screen text applies
    push: bool = False
    screen: str | None = None  # what tapping it opens; None = the message itself

    @property
    def priority(self) -> str:
        return HIGH if self.push else NORMAL


def _spec(key: str, pattern: str, subject: str, *, push: bool = False, screen: str | None = None) -> EventSpec:
    return EventSpec(key, re.compile(f"^{pattern}$"), subject, push, screen)


_CUST = r"customer:(?P<type>DOCTOR|CHEMIST|STOCKIST):(?P<id>\d+)"
_REVIEW = r"review:(?P<type>ATTENDANCE|VISIT):(?P<id>\d+)"

EVENTS: tuple[EventSpec, ...] = (
    _spec("leave.submitted", r"leave:(?P<id>\d+):SUBMITTED", "LEAVE", push=True, screen="LEAVE_APPROVAL"),
    _spec("leave.decided", r"leave:(?P<id>\d+):(?:APPROVED|REJECTED)", "LEAVE", push=True, screen="MY_LEAVES"),
    _spec("tourplan.submitted", r"tp:(?P<id>\d+):SUBMITTED:\d+", "TOURPLAN", push=True, screen="TEAM_TOUR_PLAN"),
    _spec("tourplan.decided", r"tp:(?P<id>\d+):(?:APPROVED|REJECTED|RETURNED):\d+", "TOURPLAN", push=True,
          screen="MY_TOUR_PLAN"),
    _spec("tourplan.reopened", r"tp:(?P<id>\d+):REOPENED:\d+", "TOURPLAN", screen="MY_TOUR_PLAN"),
    _spec("tourplan.late_allowed", r"tp:(?P<id>\d+):CUTOFF_OVERRIDE", "TOURPLAN", screen="MY_TOUR_PLAN"),
    _spec("tourplan.area_requested", r"tpar:(?P<id>\d+):CREATED", "TOURPLAN", push=True, screen="AREA_REQUEST"),
    _spec("tourplan.area_decided", r"tpar:(?P<id>\d+):(?:APPROVED|REJECTED)", "TOURPLAN", push=True,
          screen="AREA_REQUEST"),
    _spec("tourplan.change_requested", r"tpcr:(?P<id>\d+):CREATED", "TOURPLAN", push=True, screen="CHANGE_REQUEST"),
    _spec("tourplan.change_decided", r"tpcr:(?P<id>\d+):(?:APPROVED|REJECTED)", "TOURPLAN", push=True,
          screen="CHANGE_REQUEST"),
    _spec("task.assigned", r"task:(?P<id>\d+):ASSIGNED", "TASK", push=True, screen="TASK"),
    _spec("task.progress", r"task:(?P<id>\d+):PROGRESS:[\d-]+", "TASK", screen="TASK"),
    _spec("task.submitted", r"task:(?P<id>\d+):SUBMITTED:\d+", "TASK", screen="TASK"),
    _spec("task.approved", r"task:(?P<id>\d+):APPROVED:\d+", "TASK", screen="TASK"),
    _spec("task.sent_back", r"task:(?P<id>\d+):REJECTED:\d+", "TASK", push=True, screen="TASK"),
    _spec("task.edited", r"task:(?P<id>\d+):EDITED:\d+", "TASK", screen="TASK"),
    _spec("task.cancelled", r"task:(?P<id>\d+):CANCELLED:\d+", "TASK", screen="TASK"),
    _spec("task.reopened", r"task:(?P<id>\d+):REOPENED_BY_ADMIN:\d+", "TASK", push=True, screen="TASK"),
    _spec("task.due_soon", r"task:(?P<id>\d+):DUE:[\d-]+", "TASK", screen="TASK"),
    _spec("task.overdue", r"task:(?P<id>\d+):OVERDUE:[\d-]+", "TASK", push=True, screen="TASK"),
    _spec("task.overdue_creator", r"task:(?P<id>\d+):OVERDUE_CREATOR:[\d-]+", "TASK", screen="TASK"),
    _spec("attendance.reminder", r"att:remind:(?:IN|OUT):[\d-]+", "ATTENDANCE", push=True, screen="HOME"),
    _spec("review.rejected", _REVIEW + r":REJECTED:\d+", "REVIEW", push=True, screen="RECORD"),
    _spec("review.approved", _REVIEW + r":APPROVED:\d+", "REVIEW", screen="RECORD"),
    _spec("meeting.submitted", r"meeting:(?P<id>\d+):SUBMITTED", "MEETING", push=True, screen="MEETING"),
    _spec("meeting.decided", r"meeting:(?P<id>\d+):(?:APPROVED|REJECTED)", "MEETING", push=True, screen="MEETING"),
    _spec("customer.created", _CUST + ":CREATED", "OTHER", screen="CUSTOMER"),
    _spec("customer.assigned", _CUST + r":ASSIGNED:\d+", "OTHER", screen="CUSTOMER"),
    # its readers may no longer open the customer, so there is nothing to link to
    _spec("customer.unassigned", _CUST + r":UNASSIGNED:\d+", "OTHER"),
    _spec("customer.imported", r"import:(?P<type>DOCTOR|CHEMIST):[0-9a-f-]+", "OTHER", screen="CUSTOMER_LIST"),
    _spec("broadcast", r"broadcast:(?P<id>\d+)", "BROADCAST"),
    _spec("security.alert", r"sec:(?P<type>[A-Z_]+):(?:\d+|none):\d{10}", "SECURITY", push=True, screen="SECURITY"),
)

OTHER = _spec("other", ".*", "OTHER")


def spec_for(reference_id: str | None) -> EventSpec:
    """The event behind a reference, or ``OTHER`` (never pushed, opens nothing) when it is not a known format."""
    return next((e for e in EVENTS if e.pattern.match(reference_id or "")), OTHER)


def should_push(reference_id: str | None, *, is_important: bool = False) -> bool:
    """Policy only; the on/off setting is checked by the sender. ``is_important`` is the broadcast's own flag."""
    spec = spec_for(reference_id)
    return is_important if spec.key == "broadcast" else spec.push


def push_text(reference_id: str | None) -> tuple[str, str]:
    """Generic (title, body) for the lock screen."""
    return _PUSH_TEXT[spec_for(reference_id).subject]


def target_for(reference_id: str | None) -> tuple[str, str | None, int | None] | None:
    """``(screen, entity_type, entity_id)`` to open, or ``None`` when there is nothing beyond the message."""
    spec = spec_for(reference_id)
    if spec.screen is None:
        return None
    found = spec.pattern.match(reference_id or "")
    groups = found.groupdict() if found else {}
    return spec.screen, groups.get("type"), int(groups["id"]) if groups.get("id") else None
