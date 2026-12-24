"""Live updates: tells connected apps that their notifications changed. The endpoint is in ``ws.py``.

Only an id, a type and the unread count are sent. The apps read the content through the normal, authorized API.

* The service records what changed with ``changed(...)``. After the COMMIT (never before, never after a rollback) it is
  handed to the hub.
* The hub lives in the event loop of this one process. It uses the database only for short look-ups in a worker thread,
  one query for everybody at once, and holds no connection in between.
* Every connection's login session is checked again every 60 seconds, and at once when any session or account changes.

Nothing here can fail or delay a business operation, and a lost message is harmless: the apps also poll.

The list of connections is in memory, so all clients must be served by ONE process (as today). With several, an app
would get only the changes made through its own process and see the rest when it polls.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from anyio import to_thread
from sqlalchemy import and_, event, or_, select
from sqlalchemy.orm import ORMExecuteState, Session

from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.modules.auth.models import RefreshToken
from app.modules.notifications.models import Notification
from app.modules.notifications.repository import NotificationRepository
from app.modules.users.models import User

logger = get_logger(__name__)

MAX_PER_USER = 5
PING_SECONDS = 30  # apps treat 75 seconds of silence as a dead connection
RECHECK_SECONDS = 60
UNCHECKED_LIMIT_SECONDS = 180  # close rather than trust a session that could not be checked for this long
COALESCE_SECONDS = 0.05  # changes of the same moment share one look-up
OUTBOX_LIMIT = 100
_IN_CHUNK = 1000

# Close codes the apps act on
CLOSE_GOING_AWAY = 1001
CLOSE_TRY_LATER = 1013
CLOSE_BAD_MESSAGE = 4400
CLOSE_NOT_SIGNED_IN = 4401  # token expired, session ended or account closed: renew the token, then reconnect
CLOSE_AUTH_TIMEOUT = 4408
CLOSE_TOO_MANY = 4429

CREATED, READ, REMOVED = "created", "read", "removed"


@dataclass(frozen=True)
class Change:
    """Something happened to these users' notifications.

    New ones are found by ``dedupe_key`` or ``broadcast_id`` (rows are inserted without asking for their ids);
    otherwise ``notification_id`` is the one concerned, or ``None`` for all of them.
    """

    kind: str
    user_ids: frozenset[int]
    notification_id: int | None = None
    dedupe_key: str | None = None
    broadcast_id: int | None = None


@dataclass(eq=False)
class Connection:
    """One open app or browser tab, signed in."""

    user_id: int
    session_id: str
    expires_at: float  # of the access token (Unix time)
    checked_at: float = field(default_factory=time.monotonic)
    close_code: int | None = None
    outbox: asyncio.Queue[str | None] = field(default_factory=lambda: asyncio.Queue(OUTBOX_LIMIT + 1))

    def send(self, message: dict[str, Any]) -> None:
        """Queue a message; one slow receiver never holds up the others."""
        if self.close_code is not None:
            return
        if self.outbox.qsize() >= OUTBOX_LIMIT:
            self.close(CLOSE_TRY_LATER)
        else:
            self.outbox.put_nowait(json.dumps(message))

    def close(self, code: int) -> None:
        """Drop what is still queued and close."""
        if self.close_code is None:
            self.close_code = code
            while not self.outbox.empty():
                self.outbox.get_nowait()
            self.outbox.put_nowait(None)


def valid_sessions(db: Session, sessions: set[tuple[int, str]]) -> set[tuple[int, str]]:
    """Which (user, session) pairs may still use the API. The same rules as ``core.dependencies.get_current_user``."""
    now, wanted, found = datetime.now(UTC), list(sessions), set()
    for i in range(0, len(wanted), _IN_CHUNK):
        found |= {
            (user_id, session_id)
            for user_id, session_id in db.execute(
                select(RefreshToken.user_id, RefreshToken.family_id)
                .join(User, User.id == RefreshToken.user_id)
                .where(
                    RefreshToken.family_id.in_([s for _, s in wanted[i : i + _IN_CHUNK]]),
                    RefreshToken.is_revoked == False,
                    RefreshToken.expires_at > now,
                    User.is_active == True,
                    User.is_deleted == False,
                    or_(User.locked_until.is_(None), User.locked_until <= now),
                )
            )
        }
    return found & sessions


class RealtimeHub:
    """The open connections. Everything except ``publish`` and ``recheck`` runs in the event loop."""

    def __init__(self, sessions: Callable[[], Session] = SessionLocal) -> None:
        self.sessions = sessions
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._users: dict[int, set[Connection]] = {}
        self._changes: list[Change] = []
        self._recheck = False
        self._wake = asyncio.Event()

    # ------------------------------------------------------------------ life cycle
    @property
    def running(self) -> bool:
        return self._loop is not None

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._users, self._changes, self._recheck, self._wake = {}, [], False, asyncio.Event()
        self._tasks = [asyncio.create_task(self._pump()), asyncio.create_task(self._beat())]

    async def stop(self) -> None:
        self._loop = None
        for conn in self.connections():
            conn.close(CLOSE_GOING_AWAY)
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # ------------------------------------------------------------------ connections
    def connections(self) -> list[Connection]:
        return [c for conns in self._users.values() for c in conns]

    def add(self, conn: Connection) -> bool:
        """False when this person already has the maximum number of connections."""
        mine = self._users.setdefault(conn.user_id, set())
        if len(mine) >= MAX_PER_USER:
            return False
        mine.add(conn)
        return True

    def remove(self, conn: Connection) -> None:
        mine = self._users.get(conn.user_id, set())
        mine.discard(conn)
        if not mine:
            self._users.pop(conn.user_id, None)

    # ------------------------------------------------------------------ called from any thread
    def publish(self, changes: list[Change], *, recheck: bool = False) -> None:
        """Hand over committed changes. Never raises, never waits, and costs nothing when nobody is connected."""
        loop = self._loop
        if loop is None or not self._users:
            return
        try:
            loop.call_soon_threadsafe(self._accept, changes, recheck)
        except RuntimeError:
            pass  # the server is shutting down

    def _accept(self, changes: list[Change], recheck: bool) -> None:
        self._changes += changes
        self._recheck |= recheck
        self._wake.set()

    # ------------------------------------------------------------------ background work
    async def _query(self, work: Callable[[Session], Any]) -> Any:
        """Run ``work`` with a database session that exists only for this call, outside the event loop."""

        def run() -> Any:
            with self.sessions() as db:
                return work(db)

        return await to_thread.run_sync(run)

    async def _pump(self) -> None:
        while True:
            await self._wake.wait()
            await asyncio.sleep(COALESCE_SECONDS)
            self._wake.clear()
            changes, self._changes = self._changes, []
            recheck, self._recheck = self._recheck, False
            try:
                if recheck:  # first, so that an ended session gets nothing more
                    await self._check_sessions()
            except Exception as exc:
                logger.warning("live updates: sessions could not be checked: %s", type(exc).__name__)
            for attempt in (1, 2):  # a second try, for example after a deadlock
                try:
                    await self._deliver(changes)
                    break
                except Exception as exc:
                    logger.warning("live updates: delivery failed (try %s): %s", attempt, type(exc).__name__)

    async def _beat(self) -> None:
        """Keep connections alive and check them again every minute."""
        next_check = time.monotonic() + RECHECK_SECONDS
        while True:
            await asyncio.sleep(PING_SECONDS)
            now = time.monotonic()
            for conn in self.connections():
                if now - conn.checked_at > UNCHECKED_LIMIT_SECONDS:
                    conn.close(CLOSE_TRY_LATER)
                conn.send({"event": "ping"})
            if now >= next_check - 1:
                next_check = now + RECHECK_SECONDS
                self._accept([], True)

    async def is_valid(self, user_id: int, session_id: str) -> bool:
        pair = {(user_id, session_id)}
        return bool(await self._query(lambda db: valid_sessions(db, pair)))

    async def unread_counts(self, user_ids: set[int]) -> dict[int, int]:
        return await self._query(lambda db: NotificationRepository(db).unread_counts(user_ids))

    async def _check_sessions(self) -> None:
        conns = self.connections()
        if not conns:
            return
        wanted = {(c.user_id, c.session_id) for c in conns}
        valid = await self._query(lambda db: valid_sessions(db, wanted))
        now = time.time()
        for conn in conns:
            if (conn.user_id, conn.session_id) not in valid or conn.expires_at <= now:
                conn.close(CLOSE_NOT_SIGNED_IN)
            else:
                conn.checked_at = time.monotonic()

    async def _deliver(self, changes: list[Change]) -> None:
        """Look everything up once for all connected people, then send."""
        here = [(c, users) for c in changes if (users := c.user_ids & self._users.keys())]
        if not here:
            return
        everyone = {u for _, users in here for u in users}

        def look_up(db: Session) -> tuple[dict[int, list[dict[str, Any]]], dict[int, int]]:
            messages: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for change, users in here:
                if change.kind == CREATED:
                    for user_id, nid, kind in _created_rows(db, change, users):
                        messages[user_id].append({"event": CREATED, "id": nid, "type": kind})
                else:
                    for user_id in users:
                        messages[user_id].append({"event": change.kind, "id": change.notification_id})
            return messages, NotificationRepository(db).unread_counts(everyone)

        messages, unread = await self._query(look_up)
        for user_id, items in messages.items():
            for conn in self._users.get(user_id, set()):
                for item in items:
                    conn.send({**item, "unread_count": unread[user_id]})


def _created_rows(db: Session, change: Change, users: set[int] | frozenset[int]) -> list[Any]:
    if change.dedupe_key is not None:
        which = Notification.dedupe_key == change.dedupe_key
    elif change.broadcast_id is not None:
        which = Notification.broadcast_id == change.broadcast_id
    else:
        which = Notification.id == change.notification_id
    wanted = sorted(users)
    return [
        tuple(row)
        for i in range(0, len(wanted), _IN_CHUNK)
        for row in db.execute(
            select(Notification.user_id, Notification.id, Notification.notification_type)
            .where(and_(Notification.user_id.in_(wanted[i : i + _IN_CHUNK]), which))
        )
    ]


hub = RealtimeHub()

# ---------------------------------------------------------------------- after-commit hooks
_CHANGES, _RECHECK = "_realtime_changes", "_realtime_recheck"
_LOGIN_MODELS = (RefreshToken, User)


def changed(db: Session, change: Change) -> None:
    """Report a change made in this transaction. It is sent only if the transaction is committed."""
    db.info.setdefault(_CHANGES, []).append(change)


def _after_flush(db: Session, _context: Any) -> None:
    if any(isinstance(obj, _LOGIN_MODELS) for obj in db.dirty):
        db.info[_RECHECK] = True


def _on_execute(state: ORMExecuteState) -> None:
    """Bulk changes (``query.update``) do not appear in a flush."""
    if (state.is_update or state.is_delete) and state.bind_mapper and issubclass(state.bind_mapper.class_, _LOGIN_MODELS):
        state.session.info[_RECHECK] = True


def _after_commit(db: Session) -> None:
    if db.in_nested_transaction():
        return  # only a savepoint: the operation itself is not committed yet
    changes, recheck = db.info.pop(_CHANGES, []), db.info.pop(_RECHECK, False)
    if changes or recheck:
        hub.publish(changes, recheck=recheck)


def _after_rollback(db: Session) -> None:
    # After a savepoint's rollback the rest may still be committed. A change that did not survive finds no rows later.
    if not db.in_nested_transaction():
        db.info.pop(_CHANGES, None)
        db.info.pop(_RECHECK, None)


def register_realtime_hooks() -> None:
    """Idempotent: attach the hooks to every Session, so that no way of changing or ending a session is missed."""
    for name, hook in (
        ("after_flush", _after_flush), ("do_orm_execute", _on_execute),
        ("after_commit", _after_commit), ("after_rollback", _after_rollback),
    ):
        if not event.contains(Session, name, hook):
            event.listen(Session, name, hook)
