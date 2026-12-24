"""The notifications other modules raise: who is told, and the words they read.

Call these before the operation's ``commit()``, so the notification and the change it reports are saved together.
None of them can fail the operation (see ``service.isolated``). Reference formats: ``catalog.py``.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timezone import ist_today
from app.core.visibility import ADMIN_CODES
from app.modules.notifications import catalog
from app.modules.notifications.models import Notification
from app.modules.notifications.recipients import (
    admin_ids,
    approver_ids,
    customer_audience,
    direct_manager_ids,
)
from app.modules.notifications.service import SKIP_LOCKED, NotificationService, Recipients, isolated
from app.modules.users.models import User

approver_ids_for = approver_ids  # the name the Leave module uses


def notify_once(
    db: Session,
    user_ids: Recipients,
    *,
    notification_type: str,
    title: str,
    body: str,
    reference_id: str,
) -> int:
    """Tell each active recipient who has not got this event yet. Returns how many were told. Does not commit."""
    return len(
        NotificationService(db).notify(
            user_ids, notification_type=notification_type, title=title, body=body, reference_id=reference_id
        )
    )


def _is_admin(user: User) -> bool:
    return bool(user.role and user.role.code in ADMIN_CODES)


# ------------------------------------------------------------------ customers
def customer_created(db: Session, customer_type: str, customer_id: int, name: str, creator: User) -> None:
    """MR / Manager: everyone above them and the Admins (the customer is theirs). Admin: the other Admins only."""
    by_admin = _is_admin(creator)

    def recipients() -> list[int]:
        who = customer_audience(db, assignee_id=None if by_admin else creator.id, previous_id=None, actor_id=creator.id)
        return [*who.managers, *who.admins]

    NotificationService(db).notify(
        recipients,
        notification_type=catalog.CUSTOMER,
        title=f"New {customer_type.lower()} added",
        body=f"{creator.full_name} added {name}." + (" It is not assigned to anyone yet." if by_admin else ""),
        reference_id=f"customer:{customer_type}:{customer_id}:CREATED",
        actor_id=creator.id,
    )


def customer_assignment_changed(
    db: Session,
    customer_type: str,
    customer_id: int,
    name: str,
    actor: User,
    *,
    assignee: User | None = None,
    assignment_id: int | None = None,
    previous: User | None = None,
    closed_assignment_id: int | None = None,
) -> None:
    """Assigned (``assignee``), reassigned (both) or closed (``previous``).

    The previous assignee and the Managers above only them learn that the customer left, never who has it now.
    """
    ref = f"customer:{customer_type}:{customer_id}"
    assigned_ref, unassigned_ref = f"{ref}:ASSIGNED:{assignment_id}", f"{ref}:UNASSIGNED:{closed_assignment_id}"
    word = customer_type.title()
    with isolated(db, assigned_ref if assignee else unassigned_ref):
        who = customer_audience(
            db,
            assignee_id=assignee.id if assignee else None,
            previous_id=previous.id if previous else None,
            actor_id=actor.id,
        )
        messages: list[tuple[list[int], str, str, str]] = []
        if previous is not None:
            messages += [
                (who.previous, f"{word} no longer assigned to you", f"{name} is no longer assigned to you.",
                 unassigned_ref),
                (who.previous_managers, f"{word} unassigned", f"{name} is no longer assigned to {previous.full_name}.",
                 unassigned_ref),
            ]
        if assignee is not None:
            assigned = f"{name} was assigned to {assignee.full_name}."
            moved = f"{name} was moved from {previous.full_name} to {assignee.full_name}." if previous else assigned
            messages += [
                (who.assignee, f"{word} assigned to you", f"{actor.full_name} assigned {name} to you.", assigned_ref),
                (who.managers, f"{word} assigned", assigned, assigned_ref),
                (who.shared_managers, f"{word} reassigned", moved, assigned_ref),
                (who.admins, f"{word} reassigned" if previous else f"{word} assigned", moved, assigned_ref),
            ]
        elif previous is not None:
            messages.append(
                (who.admins, f"{word} unassigned", f"{name} is no longer assigned to {previous.full_name}.",
                 unassigned_ref)
            )
        service = NotificationService(db)
        for ids, title, body, reference_id in messages:
            service.notify(ids, notification_type=catalog.CUSTOMER, title=title, body=body, reference_id=reference_id)


def customers_imported(db: Session, customer_type: str, imported: int, failed: int, actor: User) -> None:
    """One summary for the whole file, to every Admin (also the one who ran it: there may be no other)."""
    if customer_type not in ("DOCTOR", "CHEMIST") or imported == 0:
        return
    body = f"{actor.full_name} imported {imported} {customer_type.lower()}(s)."
    if failed:
        body += f" {failed} row(s) could not be imported."
    NotificationService(db).notify(
        lambda: admin_ids(db),
        notification_type=catalog.CUSTOMER,
        title=f"{customer_type.title()} import finished",
        body=body,
        reference_id=f"import:{customer_type}:{uuid.uuid4()}",
    )


# ------------------------------------------------------------------ meetings
def meeting_submitted(db: Session, meeting_id: int, agenda: str, creator_id: int, organiser_id: int, actor: User) -> None:
    """The people who can decide it: the creator's direct Manager(s), an organiser who is a Manager, the Admins."""

    def recipients() -> list[int]:
        organiser = db.get(User, organiser_id)
        extra = [organiser_id] if organiser and organiser.role and organiser.role.code == "MANAGER" else []
        return [u for u in [*direct_manager_ids(db, creator_id), *extra, *admin_ids(db)] if u != creator_id]

    NotificationService(db).notify(
        recipients,
        notification_type=catalog.MEETING,
        title="Meeting waiting for approval",
        body=f"{actor.full_name} submitted the meeting \"{agenda}\" for approval.",
        reference_id=f"meeting:{meeting_id}:SUBMITTED",
        actor_id=actor.id,
    )


def meeting_decided(
    db: Session, meeting_id: int, agenda: str, creator_id: int, organiser_id: int, decision: str, remarks: str | None,
    actor: User,
) -> None:
    verb = decision.lower()
    NotificationService(db).notify(
        [creator_id, organiser_id],
        notification_type=catalog.MEETING,
        title=f"Meeting {verb}",
        body=f"The meeting \"{agenda}\" was {verb} by {actor.full_name}." + (f" Remarks: {remarks}" if remarks else ""),
        reference_id=f"meeting:{meeting_id}:{decision}",
        actor_id=actor.id,
    )


# ------------------------------------------------------------------ attendance / visit review
def record_reviewed(
    db: Session, entity_type: str, entity_id: int, review_id: int, owner_id: int, decision: str, comments: str | None,
    day: str, actor: User,
) -> None:
    """Tell the owner. Each review has its own reference, so an Admin's later correction is announced as well."""
    word, verb = entity_type.lower(), decision.lower()
    NotificationService(db).notify(
        [owner_id],
        notification_type=entity_type,
        title=f"{word.title()} {verb}",
        body=f"Your {word} for {day} was {verb} by {actor.full_name}."
        + (f" Reason: {comments}" if comments and decision == "REJECTED" else ""),
        reference_id=f"review:{entity_type}:{entity_id}:{decision}:{review_id}",
        actor_id=actor.id,
    )


# ------------------------------------------------------------------ tasks
def task_progress(db: Session, task_id: int, title: str, creator_id: int | None, body: str, actor: User) -> None:
    """Work started or progressed: the creator, at most once per task per day (IST)."""
    NotificationService(db).notify(
        [creator_id],
        notification_type=catalog.TASK,
        title=f"Task in progress: {title}",
        body=body,
        reference_id=f"task:{task_id}:PROGRESS:{ist_today().isoformat()}",
        actor_id=actor.id,
    )


# ------------------------------------------------------------------ security
SECURITY_ALERTS: dict[str, tuple[str, str]] = {
    "TOKEN_REUSE": ("Login token reused", "An old login token of {name} was used again. That session was signed out."),
    "LOGIN_BLOCKED_ACTIVE_DEVICE": (
        "Sign-in on a second device refused",
        "Someone tried to sign in as {name} on another device while the account was in use.",
    ),
    "DEVICE_REGISTERED": ("New device on an existing account", "{name} signed in on a new device."),
    "MOCK_LOCATION": ("Fake location detected", "A fake (mock) location was detected on the phone of {name}."),
    "GPS_REJECTED": ("Location rejected", "A submission by {name} was refused because of its location."),
    "GPS_SUSPICIOUS": ("Suspicious location", "The location sent by {name} looks suspicious."),
}
SECURITY_WINDOW = timedelta(hours=1)


def _alerts_admins(event_type: str, risk: str) -> bool:
    if event_type == "DEVICE_REGISTERED":
        return risk != "LOW"  # LOW = the account's very first device
    if event_type == "GPS_SUSPICIOUS":
        return risk in ("HIGH", "CRITICAL")
    return event_type in SECURITY_ALERTS


def security_alert(db: Session, event_type: str, risk: str, user_id: int | None) -> None:
    """Tell the Admins, at most once per event type and user in any 60 minutes.

    The look-back enforces the 60 minutes; the hour in the reference lets the database stop two simultaneous
    requests. Details (device, address, coordinates) stay on the security page.
    """
    if not _alerts_admins(event_type, risk) or not get_settings().SECURITY_NOTIFY_ADMINS:
        return
    prefix = f"sec:{event_type}:{user_id or 'none'}:"
    now = datetime.utcnow()
    with isolated(db, prefix):
        recent = (
            db.query(Notification.id)
            .with_hint(Notification, SKIP_LOCKED, "mssql")
            .filter(
                Notification.notification_type == catalog.SECURITY,
                Notification.created_at > now - SECURITY_WINDOW,
                Notification.reference_id.startswith(prefix, autoescape=True),
            )
            .first()
        )
        if recent is not None:
            return
        name = db.query(User.full_name).filter(User.id == user_id).scalar() if user_id else None
        title, body = SECURITY_ALERTS[event_type]
        NotificationService(db).notify(
            admin_ids(db),
            notification_type=catalog.SECURITY,
            title=title,
            body=body.format(name=name or "an unknown user"),
            reference_id=f"{prefix}{now:%Y%m%d%H}",
        )
