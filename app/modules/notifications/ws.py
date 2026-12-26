"""``/api/v1/ws/notifications``: the live connection of a signed-in app or browser tab.

Protocol (JSON text):

* The client's first message, within 5 seconds: ``{"type": "auth", "token": "<access token>"}``. The token is never part
  of the address, because addresses end up in logs. After renewing its token the client sends the same message again.
* The server answers ``{"event": "ready", "unread_count": 3}``, then sends
  ``{"event": "created", "id": 12, "type": "LEAVE", "unread_count": 4}``,
  ``{"event": "read" | "removed", "id": 12 or null for all, "unread_count": 3}`` and ``{"event": "ping"}``.

The route has none of the HTTP dependencies on purpose: ``get_db`` would hold a database connection for as long as the
client stays connected.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.config import get_settings
from app.core.http_security import client_ip_from_scope, limiter
from app.core.logging import get_logger
from app.core.security import decode_access_token
from app.modules.notifications.realtime import (
    CLOSE_AUTH_TIMEOUT,
    CLOSE_BAD_MESSAGE,
    CLOSE_NOT_SIGNED_IN,
    CLOSE_TOO_MANY,
    CLOSE_TRY_LATER,
    Connection,
    hub,
)

router = APIRouter(tags=["Notifications"])
logger = get_logger(__name__)

AUTH_SECONDS = 5.0
MAX_MESSAGE_CHARS = 8192  # an access token with every permission is well below this
CONNECTS_PER_MINUTE = 120  # per client address; a whole office may share one
_REFUSED = 1008  # before accept(): the client sees HTTP 403


def _origin_allowed(ws: WebSocket) -> bool:
    """Browsers name the page that connects. Apps name this server itself, or send nothing."""
    origin = ws.headers.get("origin")
    allowed = get_settings().ALLOWED_ORIGINS
    if not origin or "*" in allowed or origin in allowed:
        return True
    return urlsplit(origin).netloc.lower() == ws.headers.get("host", "").lower()


def _may_connect(ws: WebSocket) -> bool:
    settings = get_settings()
    if not settings.REALTIME_ENABLED or not hub.running or not _origin_allowed(ws):
        return False
    if settings.RATE_LIMIT_ENABLED:
        return limiter.check(f"ws:{client_ip_from_scope(ws.scope)}", CONNECTS_PER_MINUTE, 60)[0]
    return True


async def _receive(ws: WebSocket) -> str:
    message = await ws.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message.get("code") or 1005)
    return message.get("text") or ""


def _identify(text: str) -> Connection | int:
    """Who sent this auth message, or the code to close with. Does not look at the database."""
    try:
        data: Any = json.loads(text) if len(text) <= MAX_MESSAGE_CHARS else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("type") != "auth" or not isinstance(data.get("token"), str):
        return CLOSE_BAD_MESSAGE
    try:
        claims = decode_access_token(data["token"])
        # ``sid`` is required: a token without a session could not be cut off when the session ends
        return Connection(user_id=int(claims["sub"]), session_id=str(claims["sid"]), expires_at=float(claims["exp"]))
    except Exception:
        return CLOSE_NOT_SIGNED_IN


async def _sign_in(ws: WebSocket) -> Connection | int:
    try:
        text = await asyncio.wait_for(_receive(ws), AUTH_SECONDS)
    except TimeoutError:
        return CLOSE_AUTH_TIMEOUT
    conn = _identify(text)
    if isinstance(conn, int):
        return conn
    # Joined before the look-ups: a logout or a new notification during them is not missed. Nothing is sent to the
    # client until this function returns the connection.
    if not hub.add(conn):
        return CLOSE_TOO_MANY
    try:
        if not await hub.is_valid(conn.user_id, conn.session_id):
            hub.remove(conn)
            return CLOSE_NOT_SIGNED_IN
        unread = await hub.unread_counts({conn.user_id})
    except BaseException as exc:
        hub.remove(conn)
        if not isinstance(exc, Exception):
            raise  # the server is stopping
        logger.warning("live updates: sign-in could not be checked: %s", type(exc).__name__)
        return CLOSE_TRY_LATER
    conn.send({"event": "ready", "unread_count": unread[conn.user_id]})
    return conn


async def _read(ws: WebSocket, conn: Connection) -> None:
    """The only thing a client may send later is its renewed token."""
    while conn.close_code is None:
        renewed = _identify(await _receive(ws))
        if isinstance(renewed, int):
            conn.close(renewed)
        elif (renewed.user_id, renewed.session_id) != (conn.user_id, conn.session_id):
            conn.close(CLOSE_NOT_SIGNED_IN)  # someone else signed in: that needs a connection of its own
        else:
            conn.expires_at = renewed.expires_at


async def _write(ws: WebSocket, conn: Connection) -> None:
    while (message := await conn.outbox.get()) is not None:
        await ws.send_text(message)
    await ws.close(code=conn.close_code or 1000)


@router.websocket("/ws/notifications")
async def notifications_socket(ws: WebSocket) -> None:
    if not _may_connect(ws):
        await ws.close(code=_REFUSED)
        return
    await ws.accept()
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):  # RuntimeError: sending after the client left
        conn = await _sign_in(ws)
        if isinstance(conn, int):
            await ws.close(code=conn)
            return
        reader, writer = asyncio.create_task(_read(ws, conn)), asyncio.create_task(_write(ws, conn))
        try:
            await asyncio.wait({reader, writer}, return_when=asyncio.FIRST_COMPLETED)
            if conn.close_code is not None:
                await asyncio.wait({writer}, timeout=AUTH_SECONDS)  # let it say goodbye
        finally:
            hub.remove(conn)
            reader.cancel()
            writer.cancel()
            for task in (await asyncio.wait({reader, writer}))[0]:
                if not task.cancelled():
                    task.exception()  # the client went away; seen, so that asyncio does not report it
