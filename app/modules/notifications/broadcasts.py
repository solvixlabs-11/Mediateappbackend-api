"""Announcements: who may send to whom, sending exactly once, and the sent history.

* Admin: everyone, a role, one Manager's team, or chosen people. Only an Admin may mark one important (push).
* Manager: their own reporting subtree only, as a whole, below one of its Managers, or chosen people in it.
* The recipients are always worked out here from the audience; the sender's app never supplies the final list.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import HTTPException, status
from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.http_security import limiter
from app.core.visibility import ADMIN_CODES
from app.modules.audit.service import AuditService
from app.modules.notifications import recipients
from app.modules.notifications.catalog import BROADCAST_CATEGORIES
from app.modules.notifications.models import Notification, NotificationBroadcast
from app.modules.notifications.repository import history_start
from app.modules.notifications.schemas import (
    BroadcastAudience,
    BroadcastCreate,
    BroadcastOption,
    BroadcastOptionsResponse,
    BroadcastPage,
    BroadcastPreviewResponse,
    BroadcastResponse,
)
from app.modules.notifications.service import NotificationService
from app.modules.notifications.text import BROADCAST_BODY_LIMIT, TITLE_LIMIT, clean_text
from app.modules.users.models import User

ROLE_LABELS = {"MR": "Medical Representatives", "MANAGER": "Managers", "ADMIN": "Admins"}
BURST_LIMIT, BURST_SECONDS = 10, 60  # stops a runaway client; there is no daily limit


def _forbidden(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_403_FORBIDDEN, detail)


class BroadcastService:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ------------------------------------------------------------------ authorization
    @staticmethod
    def _is_admin(user: User) -> bool:
        """True for an Admin, False for a Manager; anyone else is refused."""
        role = user.role.code if user.role else ""
        if role in ADMIN_CODES:
            return True
        if role == "MANAGER":
            return False
        raise _forbidden("Only Admins and Managers can send announcements.")

    def _resolve(self, user: User, audience: BroadcastAudience) -> list[int]:
        """Active recipients of the audience, without the sender. Refuses anything outside a Manager's own team."""
        admin = self._is_admin(user)
        kind = audience.audience_type
        if kind in ("ALL", "ROLE"):
            if not admin:
                raise _forbidden("Managers can send announcements to their own team only.")
            ids = recipients.everyone_ids(self.db) if kind == "ALL" else recipients.role_ids(self.db, audience.role or "")
        elif kind == "TEAM":
            manager_id = audience.manager_id or (None if admin else user.id)
            if manager_id is None:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choose the Manager whose team should receive this.")
            if not admin and manager_id != user.id and manager_id not in recipients.team_ids(self.db, user.id):
                raise _forbidden("That Manager is outside your team.")
            ids = recipients.team_ids(self.db, manager_id)
        else:
            wanted = set(audience.user_ids or [])
            if not admin and not wanted <= set(recipients.team_ids(self.db, user.id)):
                raise _forbidden("One or more of the chosen people are outside your team.")
            ids = recipients.active_only(self.db, wanted)
            if len(ids) != len(wanted):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                    f"{len(wanted) - len(ids)} of the chosen people do not exist or are inactive.",
                )
        return [u for u in ids if u != user.id]

    # ------------------------------------------------------------------ sending
    def preview(self, user: User, audience: BroadcastAudience) -> BroadcastPreviewResponse:
        return BroadcastPreviewResponse(recipient_count=len(self._resolve(user, audience)))

    def _find(self, sender_id: int, client_uuid: str) -> NotificationBroadcast | None:
        return (
            self.db.query(NotificationBroadcast)
            .filter(NotificationBroadcast.sender_id == sender_id, NotificationBroadcast.client_uuid == client_uuid)
            .first()
        )

    def send(self, user: User, payload: BroadcastCreate) -> BroadcastResponse:
        """Send once: repeating the same ``client_uuid`` returns the first broadcast and notifies nobody again."""
        if not self._is_admin(user) and payload.is_important:
            raise _forbidden("Only an Admin can mark an announcement as important.")
        sender_id, client_uuid = user.id, str(payload.client_uuid)
        if (sent := self._find(sender_id, client_uuid)) is not None:
            return self._out(sent, duplicate=True)
        if get_settings().RATE_LIMIT_ENABLED:
            allowed, retry = limiter.check(f"broadcast:{sender_id}", BURST_LIMIT, BURST_SECONDS)
            if not allowed:
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    "Too many announcements in a short time. Please wait a moment.",
                    headers={"Retry-After": str(retry)},
                )
        ids = self._resolve(user, payload)
        if not ids:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Nobody matches this audience.")
        value = {"ROLE": payload.role, "TEAM": payload.manager_id or sender_id}.get(payload.audience_type)
        try:
            sent = self._store(
                user, ids, client_uuid=client_uuid, audience_type=payload.audience_type,
                audience_value=str(value) if value else None, title=payload.title, body=payload.body,
                category=payload.category, is_important=payload.is_important,
            )
            self.db.commit()
        except IntegrityError:
            # The same request arrived twice at once and the other one was stored first.
            self.db.rollback()
            sent = self._find(sender_id, client_uuid)
            if sent is None:
                raise
            return self._out(sent, duplicate=True)
        return self._out(sent)

    def send_to_role(self, user: User, *, title: str, body: str, category: str, role: str) -> int:
        """The older ``POST /notifications/broadcast``: same audience as always, including the sender."""
        role = (role or "ALL").upper()
        ids = recipients.everyone_ids(self.db) if role == "ALL" else recipients.role_ids(self.db, role)
        if ids:
            self._store(
                user, ids, client_uuid=str(uuid.uuid4()), audience_type="ALL" if role == "ALL" else "ROLE",
                audience_value=None if role == "ALL" else role, title=clean_text(title), body=clean_text(body),
                category=category.upper(), is_important=False,
            )
            self.db.commit()
        return len(ids)

    def _store(self, user: User, ids: list[int], **values) -> NotificationBroadcast:
        row = NotificationBroadcast(sender_id=user.id, recipient_count=len(ids), created_at=datetime.utcnow(), **values)
        self.db.add(row)
        self.db.flush()
        # Not the "never fail the caller" path: here the notifications ARE the operation, so an error is reported.
        NotificationService(self.db).add_rows(
            ids, notification_type=row.category, title=row.title, body=row.body, reference_id=f"broadcast:{row.id}",
            broadcast_id=row.id, is_important=row.is_important,
        )
        AuditService.record(
            self.db, user_id=user.id, module="NOTIFICATIONS", action="BROADCAST", entity_type="NotificationBroadcast",
            entity_id=str(row.id), channel="API",
            summary=f"Announcement {row.id} sent to {len(ids)} people ({row.audience_type})",
        )
        return row

    # ------------------------------------------------------------------ options and history
    def options(self, user: User) -> BroadcastOptionsResponse:
        admin = self._is_admin(user)
        types = {"ALL": "Everyone", "ROLE": "By role"} if admin else {}
        types |= {"TEAM": "A Manager's team" if admin else "My team", "USERS": "Selected people"}

        def opts(items: dict[str, str]) -> list[BroadcastOption]:
            return [BroadcastOption(value=v, label=label) for v, label in items.items()]

        return BroadcastOptionsResponse(
            audience_types=opts(types),
            roles=opts(ROLE_LABELS) if admin else [],
            categories=opts(BROADCAST_CATEGORIES),
            can_mark_important=admin,
            team_size=None if admin else len(recipients.team_ids(self.db, user.id)),
            title_max_length=TITLE_LIMIT,
            body_max_length=BROADCAST_BODY_LIMIT,
        )

    def _visible(self, user: User):
        q = self.db.query(NotificationBroadcast).filter(NotificationBroadcast.created_at >= history_start())
        return q if self._is_admin(user) else q.filter(NotificationBroadcast.sender_id == user.id)

    def history(self, user: User, skip: int, limit: int) -> BroadcastPage:
        q = self._visible(user)
        total = q.count()
        rows = q.order_by(NotificationBroadcast.id.desc()).offset(skip).limit(limit).all()
        reads, names = self._read_counts([r.id for r in rows]), self._names({r.sender_id for r in rows})
        return BroadcastPage(
            total=total, items=[self._build(r, reads.get(r.id, 0), names.get(r.sender_id)) for r in rows]
        )

    def get(self, user: User, broadcast_id: int) -> BroadcastResponse:
        row = self._visible(user).filter(NotificationBroadcast.id == broadcast_id).first()
        if row is None:  # also for another sender's broadcast: a Manager is not told that it exists
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Announcement not found.")
        return self._out(row)

    def _read_counts(self, ids: list[int]) -> dict[int, int]:
        if not ids:
            return {}
        read = func.sum(case((Notification.is_read == True, 1), else_=0))  # noqa: E712
        rows = (
            self.db.query(Notification.broadcast_id, read)
            .filter(Notification.broadcast_id.in_(ids))
            .group_by(Notification.broadcast_id)
            .all()
        )
        return {bid: int(n or 0) for bid, n in rows}

    def _names(self, ids: set[int]) -> dict[int, str]:
        return dict(self.db.query(User.id, User.full_name).filter(User.id.in_(ids)).all()) if ids else {}

    def _out(self, row: NotificationBroadcast, *, duplicate: bool = False) -> BroadcastResponse:
        out = self._build(row, self._read_counts([row.id]).get(row.id, 0), self._names({row.sender_id}).get(row.sender_id))
        out.duplicate = duplicate
        return out

    @staticmethod
    def _build(row: NotificationBroadcast, read_count: int, sender_name: str | None) -> BroadcastResponse:
        return BroadcastResponse(
            id=row.id, client_uuid=row.client_uuid, sender_id=row.sender_id, sender_name=sender_name,
            audience_type=row.audience_type, audience_value=row.audience_value, title=row.title, body=row.body,
            category=row.category, is_important=row.is_important, recipient_count=row.recipient_count,
            read_count=read_count, created_at=row.created_at,
        )
