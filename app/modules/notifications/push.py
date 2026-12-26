"""Expo's push API: the on/off setting, the two requests, and what each answer means. No database writes.

Push is OFF unless the system setting ``notifications.push_enabled`` is ON. Only ``delivery.py`` may call
``send_messages`` and ``fetch_receipts``, and it checks the setting immediately before each request.

STATUS: tested against simulated Expo answers only. Real delivery has NOT been tested with an Expo project and a
physical device, so push must not be described as working until that has been done.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.modules.settings.models import AppSetting

logger = get_logger(__name__)

SETTING_KEY = "notifications.push_enabled"
SEND_URL = "https://exp.host/--/api/v2/push/send"
RECEIPTS_URL = "https://exp.host/--/api/v2/push/getReceipts"
BATCH_SIZE = 100  # Expo's limit for one send request
RECEIPT_BATCH = 300
TIMEOUT_SECONDS = 10.0

_TOKEN = re.compile(r"Expo(?:nent)?PushToken\[[^\[\]\s]+\]")
_ANY_TOKEN = re.compile(r"Expo(?:nent)?PushToken\[[^\]]*\]?")

# What an answer means for one message
OK = "OK"
INVALID_TOKEN = "INVALID_TOKEN"  # the app is no longer installed there, or the token was replaced
REFUSED = "REFUSED"  # certainly not sent; sending again later may work
REJECTED = "REJECTED"  # certainly not sent, and sending the same again cannot work
UNKNOWN = "UNKNOWN"  # it may have been sent

_PERMANENT = {"MessageTooBig"}
# The request never left this server
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError)


@dataclass(frozen=True)
class Outcome:
    kind: str
    ticket_id: str | None = None
    code: str | None = None
    message: str | None = None


def push_on_since(db: Session) -> datetime | None:
    """When push was last switched on (naive UTC), or ``None`` while it is OFF.

    Read from the database every time: the settings cache is per process, so another process may have switched it off.
    """
    row = db.query(AppSetting.value, AppSetting.updated_at).filter(AppSetting.key == SETTING_KEY).first()
    if row is None or (row[0] or "").strip().upper() not in ("ON", "TRUE", "1", "YES"):
        return None
    changed: datetime = row[1]
    return changed.astimezone(UTC).replace(tzinfo=None) if changed.tzinfo else changed


def is_expo_token(token: str) -> bool:
    return _TOKEN.fullmatch(token) is not None


def mask(text: str) -> str:
    """Expo's error texts repeat the push token; it must not reach the log or the delivery table."""
    return _ANY_TOKEN.sub("[token]", text)


def _client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_SECONDS, headers={"Accept": "application/json"})


def _post(url: str, payload: Any) -> httpx.Response:
    with _client() as client:
        return client.post(url, json=payload)


def _outcome(item: Any) -> Outcome:
    """One ticket or receipt."""
    if not isinstance(item, dict) or item.get("status") not in ("ok", "error"):
        return Outcome(UNKNOWN, code="BAD_ANSWER")
    if item["status"] == "ok":
        return Outcome(OK, ticket_id=str(item["id"]) if item.get("id") else None)
    details = item.get("details")
    code = str((details.get("error") if isinstance(details, dict) else None) or "ExpoError")
    kind = INVALID_TOKEN if code == "DeviceNotRegistered" else REJECTED if code in _PERMANENT else REFUSED
    return Outcome(kind, code=mask(code)[:50], message=mask(str(item.get("message") or ""))[:255] or None)


def send_messages(messages: list[dict[str, Any]]) -> list[Outcome]:
    """Send up to ``BATCH_SIZE`` messages. Returns one outcome per message, in the same order. Never raises."""

    def everyone(kind: str, code: str) -> list[Outcome]:
        return [Outcome(kind, code=code)] * len(messages)

    try:
        res = _post(SEND_URL, messages)
    except _NOT_SENT as exc:
        return everyone(REFUSED, type(exc).__name__)
    except Exception as exc:  # e.g. no answer in time: Expo may have accepted the messages
        return everyone(UNKNOWN, type(exc).__name__)
    if res.status_code == 400 and len(messages) > 1:
        # Expo refuses the whole request for one bad message: split it, so that the others still go out
        half = len(messages) // 2
        return send_messages(messages[:half]) + send_messages(messages[half:])
    if res.status_code != 200:
        return everyone(REFUSED, f"HTTP_{res.status_code}")
    try:
        tickets = res.json()["data"]
    except (ValueError, KeyError, TypeError):
        return everyone(UNKNOWN, "BAD_ANSWER")
    if not isinstance(tickets, list) or len(tickets) != len(messages):
        return everyone(UNKNOWN, "BAD_ANSWER")
    return [_outcome(t) for t in tickets]


def fetch_receipts(ticket_ids: list[str]) -> dict[str, Outcome]:
    """Final results by ticket id. Tickets without a result yet are missing. Never raises."""
    try:
        res = _post(RECEIPTS_URL, {"ids": ticket_ids})
        data = res.json()["data"] if res.status_code == 200 else None
        if isinstance(data, dict):
            return {str(k): _outcome(v) for k, v in data.items()}
        logger.warning("push receipts could not be read: HTTP %s", res.status_code)
    except Exception as exc:
        logger.warning("push receipts could not be read: %s", type(exc).__name__)
    return {}
