"""Route deviation ORM model: an MR working outside the planned route, approved by the manager."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import StandardAuditMixin


class RouteDeviation(Base, StandardAuditMixin):
    """A request to cover a route / city / area that is not in the approved plan for a day."""

    __tablename__ = "route_deviations"

    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=False, index=True
    )
    deviation_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territories.id"), nullable=True
    )
    city_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("cities.id"), nullable=True)
    area_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(50), default="SUBMITTED", nullable=False, index=True
    )  # SUBMITTED, APPROVED, REJECTED
    decided_by_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The Monthly Tour Plan day this deviation departs from (the employee's approved entry for that date, if any)
    plan_entry_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tp_plan_entries.id", name="fk_route_deviations_plan_entry_id"), nullable=True,
        index=True,
    )

    user: Mapped[User] = relationship("User", foreign_keys=[user_id])  # type: ignore # noqa: F821
    decided_by: Mapped[User | None] = relationship(  # type: ignore # noqa: F821
        "User", foreign_keys=[decided_by_id]
    )
    territory: Mapped[Territory | None] = relationship("Territory")  # type: ignore # noqa: F821
    city: Mapped[City | None] = relationship("City")  # type: ignore # noqa: F821
    area: Mapped[Area | None] = relationship("Area")  # type: ignore # noqa: F821
