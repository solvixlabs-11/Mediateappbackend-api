"""``employee_area_assignments``: which working areas Admin has given to an MR or Manager (history is kept).

A row is the CURRENT assignment while ``is_active`` is set; closing it stamps ``unassigned_at`` / ``unassigned_by``.
Rows are never deleted or re-opened: assigning the same area again later inserts a new row, so the complete
history of who held which area, and who changed it, stays readable.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin, utc_now


class EmployeeAreaAssignment(Base, StandardAuditMixin):
    __tablename__ = "employee_area_assignments"
    __table_args__ = (
        CheckConstraint(
            "(is_active = 1 AND unassigned_at IS NULL AND unassigned_by IS NULL)"
            " OR (is_active = 0 AND unassigned_at IS NOT NULL AND unassigned_by IS NOT NULL)",
            name="CK_eaa_state",
        ),
        CheckConstraint("is_deleted = 0", name="CK_eaa_not_deleted"),
        Index(
            "UX_eaa_active_employee_area",
            "employee_id",
            "area_id",
            unique=True,
            sqlite_where=text("is_active = 1"),
            mssql_where=text("is_active = 1"),
        ),
        Index("IX_eaa_area_active", "area_id", "is_active"),
        Index("IX_eaa_employee_active", "employee_id", "is_active"),
    )

    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    area_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("areas.id"), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    assigned_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unassigned_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
