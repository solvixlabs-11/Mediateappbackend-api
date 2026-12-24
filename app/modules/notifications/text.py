"""Notification text rules: Hindi, English and mixed text are stored exactly as written, and never cut silently.

Limits offered to senders are counted in characters. The columns are NVARCHAR, whose size is counted in UTF-16
units (an emoji takes two), so each column is at least twice its limit and a text that passes validation always fits.
"""

from __future__ import annotations

import unicodedata

from app.core.logging import get_logger

logger = get_logger(__name__)

TITLE_COLUMN = 500  # notifications.title NVARCHAR(500)
BROADCAST_TITLE_COLUMN = 300  # notification_broadcasts.title NVARCHAR(300)
TITLE_LIMIT = 150
BROADCAST_BODY_LIMIT = 2000


def clean_text(value: str) -> str:
    """Normalise to NFC, drop control characters and trim.

    The zero-width joiner / non-joiner are kept: Hindi needs them to form the right letters.
    """
    text = unicodedata.normalize("NFC", value)
    # Cc = control characters, Cs = half of a broken emoji (it cannot be stored or sent as UTF-8)
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs")).strip()


def utf16_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def fit_title(value: str) -> str:
    """A system-built title that fits the column. The longest one today is far below it; if a future one is not,
    it is shortened visibly (with an ellipsis, never through the middle of an emoji) and logged."""
    title = clean_text(value)
    if utf16_units(title) <= TITLE_COLUMN:
        return title
    logger.warning("notification title of %d characters shortened to fit", len(title))
    while utf16_units(title) > TITLE_COLUMN - 1:
        title = title[:-1]
    return title.rstrip() + "…"
