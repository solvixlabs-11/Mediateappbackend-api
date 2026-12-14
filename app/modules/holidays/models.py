"""Holiday Master: dated holidays, national (all states) or for one state. Admin maintained.

Replaces the old ``master_items`` rows of type HOLIDAY, which had no date column (the date was part of the name).
Those rows were copied here by migration ``y9a0b1c2d3e4`` and are left untouched as history.
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin

HOLIDAY_TYPES = ("NATIONAL", "GAZETTED", "STATE", "COMPANY", "OPTIONAL")


class Holiday(Base, StandardAuditMixin):
    __tablename__ = "holidays"
    __table_args__ = (
        CheckConstraint(
            "holiday_type IN (" + ", ".join(f"'{t}'" for t in HOLIDAY_TYPES) + ")", name="CK_holidays_type"
        ),
        Index("IX_holidays_date_state", "holiday_date", "state_id"),
    )

    holiday_date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    holiday_type: Mapped[str] = mapped_column(String(20), nullable=False, default="NATIONAL")
    # NULL = applies in every state
    state_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("states.id"), nullable=True)
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)
