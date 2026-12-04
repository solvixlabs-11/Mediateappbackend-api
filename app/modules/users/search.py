"""SQL search helpers for users.

``User.employee_code`` is a Python property (``EMP-0003`` derived from the primary key), not a column, so it
cannot be used in ``.ilike()``. This builds an equivalent SQL clause.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, String, cast

from app.modules.users.models import User


def user_search_clause(term: str) -> ColumnElement[bool]:
    """Match users by full name, or by employee code (``EMP-0003``, ``0003`` or ``3``)."""
    term = term.strip()
    clause: ColumnElement[bool] = User.full_name.ilike(f"%{term}%")
    digits = term.upper().removeprefix("EMP-").strip().lstrip("0")
    if digits.isdigit():
        clause = clause | cast(User.id, String).like(f"%{digits}%")
    return clause
