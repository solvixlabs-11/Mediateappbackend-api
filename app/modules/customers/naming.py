"""How a doctor's name is shown in lists, reports and dashboards."""

from __future__ import annotations

import re

# "Dr. ", "Dr ", "DR.", "dr." at the start of a saved name already carry the title
_HAS_TITLE = re.compile(r"^\s*dr\b\.?", re.IGNORECASE)


def doctor_display_name(full_name: str | None) -> str:
    """'Dr. <name>', without doubling the title when the saved name already starts with it."""
    name = (full_name or "").strip()
    if not name:
        return "Dr."
    if _HAS_TITLE.match(name):
        return "Dr. " + _HAS_TITLE.sub("", name, count=1).strip()
    return f"Dr. {name}"
