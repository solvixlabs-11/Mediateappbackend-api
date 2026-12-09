"""Territory Hierarchy mapping table.

One row = one employee mapped to one Territory Master record (with optional parent / reference territory,
designation and tracking flags). History is kept: a change closes the old row (``is_active = False``,
``unassigned_at`` set) and opens a new one; rows are never overwritten or deleted.

The employee's manager stays in the existing ``manager_mr_assignments`` table (read by ``core.visibility``);
the service writes both in one transaction and keeps ``manager_id`` here as the history snapshot.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin, utc_now


class EmployeeTerritoryMapping(Base, StandardAuditMixin):
    """Employee -> Territory Master mapping (with manager snapshot and tracking flags)."""

    __tablename__ = "employee_territory_mappings"
    __table_args__ = (
        # at most one ACTIVE mapping per employee; any number of closed (history) rows
        Index(
            "uq_etm_active_employee",
            "employee_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            mssql_where=text("is_active = 1"),
        ),
    )

    employee_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=False, index=True
    )
    territory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("territory_masters.id"), nullable=False, index=True
    )
    parent_territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territory_masters.id"), nullable=True, index=True
    )
    ref_territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territory_masters.id"), nullable=True
    )
    manager_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=True, index=True
    )
    designation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("designations.id"), nullable=True
    )
    ref_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    location_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_live_trackable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    geofence_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
