"""Expo push sender (PREPARED, off by default, not yet verified against a real device).

Switched on by the system setting ``notifications.push_enabled`` (default OFF). It posts the stored device tokens
that look like Expo tokens to Expo's push API in batches. It is deliberately best effort: it never raises, and the
in-app notification row is the source of truth, so a failed push loses nothing.

STATUS: the sender and its unit tests (with a fake transport) exist. Real delivery has NOT been tested against an
Expo project / physical device, so push must not be described as working until that has been done.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import true
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.modules.notifications.models import DeviceToken
from app.modules.settings.service import SettingsService

logger = get_logger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
BATCH_SIZE = 100

Transport = Callable[[list[dict[str, Any]]], None]


def push_enabled(db: Session) -> bool:
    return SettingsService(db).get_setting_value("notifications.push_enabled", "OFF").strip().upper() in (
        "ON", "TRUE", "1", "YES",
    )


def _http_transport(messages: list[dict[str, Any]]) -> None:
    import httpx

    httpx.post(EXPO_PUSH_URL, json=messages, timeout=5.0, headers={"Accept": "application/json"})


def expo_tokens_for(db: Session, user_ids: list[int]) -> list[str]:
    rows = (
        db.query(DeviceToken.token)
        .filter(DeviceToken.user_id.in_(user_ids), DeviceToken.is_active == true())
        .all()
    )
    return [t for (t,) in rows if t.startswith(("ExponentPushToken[", "ExpoPushToken["))]


def send_push(
    db: Session,
    user_ids: list[int],
    title: str,
    body: str,
    data: dict[str, Any] | None = None,
    *,
    transport: Transport | None = None,
) -> int:
    """Send to every Expo token of ``user_ids``. Returns the number of messages handed to the transport."""
    try:
        if not user_ids or not push_enabled(db):
            return 0
        tokens = expo_tokens_for(db, user_ids)
        send = transport or _http_transport
        sent = 0
        for i in range(0, len(tokens), BATCH_SIZE):
            batch = [
                {"to": t, "title": title, "body": body, "data": data or {}, "sound": "default"}
                for t in tokens[i : i + BATCH_SIZE]
            ]
            send(batch)
            sent += len(batch)
        return sent
    except Exception as exc:  # never let push break a business action
        logger.warning("push delivery failed: %s", exc)
        return 0
