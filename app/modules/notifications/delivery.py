"""Push delivery: the outbox (``notification_deliveries``) and the worker that empties it.

``enqueue`` adds one row per notification that may be pushed, in the same transaction as the notification. No request
ever talks to Expo; only ``DeliveryWorker`` does. A row's life::

    PENDING -> SENDING -> SENT -> DELIVERED    Google or Apple accepted it (not: the person saw it)
       ^          |---------+--> FAILED
       |          `-> PENDING    Expo refused it for now: again after 1, 5, 15, 60 and 180 minutes
       `---------------> SKIPPED never sent: push OFF, too old, nobody signed in on a phone, inactive account

While push is OFF nothing is sent and nothing is kept for later: rows are created as SKIPPED, and rows still waiting
are changed to SKIPPED.

A message is sent at most once per confirmed refusal:

* A row is claimed by one UPDATE that requires it to be PENDING, so several workers never take the same one.
* ``sent_at`` is committed just BEFORE the request. If the worker dies, a claimed row without it was certainly not sent
  and goes back to PENDING; a row with it may have been sent, so it ends as FAILED / OUTCOME_UNKNOWN instead of
  risking a second push. The notification itself is in the person's inbox either way.
* A worker changes only rows it still holds (same ``claimed_at``), so one that was slow cannot overwrite another's work.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.modules.auth.models import RefreshToken
from app.modules.notifications import push
from app.modules.notifications.catalog import push_text
from app.modules.notifications.models import DeviceToken, Notification, NotificationDelivery
from app.modules.notifications.repository import insert_each
from app.modules.users.models import User

logger = get_logger(__name__)

PENDING, SENDING, SENT, DELIVERED = "PENDING", "SENDING", "SENT", "DELIVERED"
FAILED, SKIPPED = "FAILED", "SKIPPED"

RETRY_MINUTES = (1, 5, 15, 60, 180)
MAX_AGE = timedelta(hours=6)  # an older notification is never pushed
STALE_CLAIM = timedelta(minutes=5)  # a row held longer than this belongs to a worker that died
RECEIPT_AFTER, RECEIPT_UNTIL = timedelta(minutes=15), timedelta(hours=24)  # Expo keeps receipts for a day
SAVE_TRIES = 4
MAX_BATCHES = 10  # per run, so that one run cannot go on without end

_D = NotificationDelivery.__table__.c
_IN_CHUNK = 1000
# Leave rows that another transaction holds for the next run. Waiting for them could end in a deadlock.
_SKIP_LOCKED = "WITH (READPAST, ROWLOCK)"


def enqueue(db: Session, user_ids: list[int], *, dedupe_key: str | None, broadcast_id: int | None) -> None:
    """Add the outbox rows for notifications just inserted in this transaction."""
    on = push.push_on_since(db) is not None
    event = Notification.broadcast_id == broadcast_id if broadcast_id else Notification.dedupe_key == dedupe_key
    new: list[Any] = []
    for i in range(0, len(user_ids), _IN_CHUNK):
        new += db.execute(
            select(Notification.id, Notification.created_at).with_hint(Notification, _SKIP_LOCKED, "mssql")
            .where(Notification.user_id.in_(user_ids[i : i + _IN_CHUNK]), event)
        ).all()
    insert_each(
        db,
        NotificationDelivery.__table__,
        [
            {
                "notification_id": nid, "status": PENDING if on else SKIPPED, "error_code": None if on else "PUSH_OFF",
                "next_attempt_at": created_at, "created_at": created_at,
            }
            for nid, created_at in new
        ],
    )


class DeliveryWorker:
    """Sends what is due. Any number may run at once, in any number of processes."""

    def __init__(self, sessions: Callable[[], Session], clock: Callable[[], datetime] = datetime.utcnow) -> None:
        self._sessions, self._now = sessions, clock
        self.stopping = threading.Event()

    def run_once(self) -> dict[str, int]:
        """One round. Returns how many rows ended in each way."""
        done: Counter[str] = Counter()
        with self._sessions() as db:
            self._recover(db, done)
            self._drop_unsendable(db, done)
            for _ in range(MAX_BATCHES):
                if self.stopping.is_set() or not self._send_batch(db, done):
                    break
            if not self.stopping.is_set():
                self._check_receipts(db, done)
        return dict(done)

    # ------------------------------------------------------------------ housekeeping
    @staticmethod
    def _update(db: Session, *where: Any, **values: Any) -> int:
        """Change every matching row, except rows locked at this moment: the next run gets those."""
        stmt = update(NotificationDelivery.__table__).with_hint(_SKIP_LOCKED, dialect_name="mssql")
        return db.execute(stmt.where(*where).values(**values)).rowcount  # type: ignore[attr-defined]

    @staticmethod
    def _store(db: Session, save: Callable[[], Counter[str]]) -> Counter[str]:
        """Save Expo's answers. They cannot be asked for again, so a database conflict is tried again at once."""
        for _ in range(SAVE_TRIES - 1):
            try:
                saved = save()
                db.commit()
                return saved
            except DBAPIError:
                db.rollback()
        saved = save()
        db.commit()
        return saved

    def _recover(self, db: Session, done: Counter[str]) -> None:
        """Release rows held by a worker that died."""
        dead = (_D.status == SENDING, or_(_D.claimed_at.is_(None), _D.claimed_at < self._now() - STALE_CLAIM))
        done["recovered"] += self._update(db, *dead, _D.sent_at.is_(None), status=PENDING, claimed_at=None)
        done["unknown"] += self._update(db, *dead, _D.sent_at.isnot(None), status=FAILED, error_code="OUTCOME_UNKNOWN")
        db.commit()

    def _drop_unsendable(self, db: Session, done: Counter[str]) -> None:
        """Skip what waits while push is OFF, what was created before it was last switched ON, and what is too old."""
        since = push.push_on_since(db)
        waiting = [_D.status == PENDING] + ([_D.created_at < since] if since else [])
        done["push_off"] += self._update(db, *waiting, status=SKIPPED, error_code="PUSH_OFF")
        done["expired"] += self._update(
            db, _D.status == PENDING, _D.created_at < self._now() - MAX_AGE,
            status=case((_D.attempts > 0, FAILED), else_=SKIPPED), error_code="EXPIRED",
        )
        db.commit()

    # ------------------------------------------------------------------ sending
    def _claim(self, db: Session) -> tuple[list[int], datetime]:
        now = self._now()
        claimed_at = now.replace(microsecond=0)  # SQL Server rounds DATETIME to 3 ms; whole seconds compare exactly
        due = (_D.status == PENDING, _D.next_attempt_at <= now, _D.created_at >= now - MAX_AGE)
        ids = db.scalars(
            select(_D.id).with_hint(NotificationDelivery.__table__, _SKIP_LOCKED, "mssql")
            .where(*due).order_by(_D.next_attempt_at, _D.id).limit(push.BATCH_SIZE)
        ).all()
        if not ids:
            db.rollback()
            return [], claimed_at
        # The status is tested again here: whoever updates first gets the row, everyone else gets nothing.
        mine = db.scalars(
            update(NotificationDelivery.__table__).with_hint(_SKIP_LOCKED, dialect_name="mssql")
            .where(_D.id.in_(ids), *due).values(status=SENDING, claimed_at=claimed_at, sent_at=None).returning(_D.id)
        ).all()
        db.commit()
        return list(mine), claimed_at

    def _settle(self, db: Session, delivery_id: int, held_since: datetime, /, **values: Any) -> bool:
        """Change a row this worker still holds; False when it no longer does."""
        stmt = update(NotificationDelivery.__table__).where(
            _D.id == delivery_id, _D.status == SENDING, _D.claimed_at == held_since
        )
        return db.execute(stmt.values(**values)).rowcount == 1  # type: ignore[attr-defined]

    def _tokens(self, db: Session, user_ids: set[int]) -> dict[int, DeviceToken]:
        """Each person's newest usable phone: token active, and its login session still open."""
        rows = (
            db.query(DeviceToken)
            .filter(
                DeviceToken.user_id.in_(user_ids),
                DeviceToken.is_active == True,
                select(RefreshToken.id)
                .where(
                    RefreshToken.family_id == DeviceToken.session_id,
                    RefreshToken.user_id == DeviceToken.user_id,
                    RefreshToken.is_revoked == False,
                    RefreshToken.expires_at > self._now().replace(tzinfo=UTC),
                )
                .exists(),
            )
            .order_by(DeviceToken.updated_at, DeviceToken.id)
            .all()
        )
        found: dict[int, DeviceToken] = {}
        for row in rows:
            if push.is_expo_token(row.token):
                found[row.user_id] = row
            else:
                self._deactivate(db, row.id, self._now())
        return found

    def _deactivate(self, db: Session, token_id: int | None, sent_at: datetime | None) -> None:
        """Switch a dead token off, unless the app has registered it again since we used it."""
        now = self._now()
        db.execute(
            update(DeviceToken.__table__)
            .where(
                DeviceToken.id == token_id, DeviceToken.is_active == True, DeviceToken.updated_at <= (sent_at or now)
            )
            .values(is_active=False, deactivated_at=now, deactivated_reason="EXPO_INVALID", updated_at=now)
        )

    def _send_batch(self, db: Session, done: Counter[str]) -> bool:
        """Claim, check and send up to 100 rows. False when nothing was due."""
        ids, claimed_at = self._claim(db)
        if not ids:
            return False
        rows = db.execute(
            select(
                _D.id, _D.attempts, _D.created_at, Notification.id.label("nid"), Notification.user_id,
                Notification.notification_type, Notification.reference_id,
            )
            .join(Notification, Notification.id == _D.notification_id)
            .where(_D.id.in_(ids)).order_by(_D.id)
        ).all()
        people = {r.user_id for r in rows}
        active = set(db.scalars(
            select(User.id).where(User.id.in_(people), User.is_active == True, User.is_deleted == False)
        ))
        tokens = self._tokens(db, people)
        if push.push_on_since(db) is None:  # switched off since this run began
            done["push_off"] += sum(
                self._settle(db, r.id, claimed_at, status=SKIPPED, error_code="PUSH_OFF") for r in rows
            )
            db.commit()
            return False
        now = self._now()
        batch, messages = [], []
        for r in rows:
            token = tokens.get(r.user_id)
            if r.user_id not in active or token is None:
                reason = "NO_DEVICE" if r.user_id in active else "USER_INACTIVE"
                done["skipped"] += self._settle(db, r.id, claimed_at, status=SKIPPED, error_code=reason)
            elif self._settle(db, r.id, claimed_at, sent_at=now, attempts=r.attempts + 1, device_token_id=token.id):
                title, body = push_text(r.reference_id)
                batch.append((r, token.id))
                messages.append({
                    "to": token.token, "title": title, "body": body, "sound": "default", "priority": "high",
                    "data": {"nid": r.nid, "type": r.notification_type},
                    # a phone that is offline must not show it hours later either
                    "ttl": max(1, int((r.created_at + MAX_AGE - now).total_seconds())),
                })
        db.commit()  # the marker is stored and no transaction stays open during the request
        if messages:
            answers = list(zip(batch, push.send_messages(messages), strict=True))

            def save() -> Counter[str]:
                saved: Counter[str] = Counter()
                for (r, token_id), outcome in answers:
                    values = self._after(outcome, r.attempts + 1)
                    if self._settle(db, r.id, claimed_at, **values):
                        saved["retry" if values["status"] == PENDING else values["status"].lower()] += 1
                    if outcome.kind == push.INVALID_TOKEN:
                        self._deactivate(db, token_id, now)
                        saved["invalid_tokens"] += 1
                return saved

            done.update(self._store(db, save))
        return True

    def _after(self, outcome: push.Outcome, attempts: int) -> dict[str, Any]:
        """The row's new values after attempt number ``attempts``."""
        if outcome.kind == push.OK:
            return {"status": SENT, "expo_ticket_id": outcome.ticket_id, "error_code": None, "error_message": None}
        error = {"error_code": outcome.code, "error_message": outcome.message}
        if outcome.kind == push.UNKNOWN:
            return {"status": FAILED, "error_code": "OUTCOME_UNKNOWN", "error_message": outcome.code}
        if outcome.kind == push.REFUSED and attempts <= len(RETRY_MINUTES):
            wait = timedelta(minutes=RETRY_MINUTES[attempts - 1])
            return {"status": PENDING, "next_attempt_at": self._now() + wait, "claimed_at": None, "sent_at": None, **error}
        return {"status": FAILED, **error}

    # ------------------------------------------------------------------ receipts
    def _check_receipts(self, db: Session, done: Counter[str]) -> None:
        """Ask Expo what became of messages it accepted 15 minutes to 24 hours ago."""
        if push.push_on_since(db) is None:
            db.rollback()
            return
        now = self._now()
        due = (
            _D.status == SENT, _D.expo_ticket_id.isnot(None),
            _D.sent_at <= now - RECEIPT_AFTER, _D.sent_at >= now - RECEIPT_UNTIL,
            or_(_D.receipt_checked_at.is_(None), _D.receipt_checked_at <= now - RECEIPT_AFTER),
        )
        ids = db.scalars(
            select(_D.id).with_hint(NotificationDelivery.__table__, _SKIP_LOCKED, "mssql")
            .where(*due).order_by(_D.sent_at, _D.id).limit(push.RECEIPT_BATCH)
        ).all()
        rows = db.execute(
            update(NotificationDelivery.__table__).with_hint(_SKIP_LOCKED, dialect_name="mssql")
            .where(_D.id.in_(ids), *due).values(receipt_checked_at=now)
            .returning(_D.id, _D.expo_ticket_id, _D.device_token_id, _D.sent_at)
        ).all() if ids else []
        db.commit()
        if not rows:
            return
        receipts = push.fetch_receipts([r.expo_ticket_id for r in rows])

        def save() -> Counter[str]:
            saved: Counter[str] = Counter()
            for r in rows:
                outcome = receipts.get(r.expo_ticket_id)
                if outcome is None or outcome.kind == push.UNKNOWN:
                    continue  # no result yet: asked again in 15 minutes
                values: dict[str, Any] = {"status": DELIVERED}
                if outcome.kind != push.OK:
                    values = {"status": FAILED, "error_code": outcome.code, "error_message": outcome.message}
                if outcome.kind == push.INVALID_TOKEN:
                    self._deactivate(db, r.device_token_id, r.sent_at)
                    saved["invalid_tokens"] += 1
                change = update(NotificationDelivery.__table__).where(_D.id == r.id, _D.status == SENT).values(**values)
                saved[values["status"].lower()] += db.execute(change).rowcount  # type: ignore[attr-defined]
            return saved

        done.update(self._store(db, save))
