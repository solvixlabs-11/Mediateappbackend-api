"""Customers (Hospitals, Doctors, Chemists, Stockists) SQLAlchemy ORM models."""

from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import StandardAuditMixin, utc_now

if TYPE_CHECKING:
    from app.modules.masters.models import Area
    from app.modules.territories.models import Territory


class Hospital(Base, StandardAuditMixin):
    """Hospital and medical institution customer."""

    __tablename__ = "hospitals"

    name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    type: Mapped[str] = mapped_column(String(50), default="General", nullable=False)
    contact_person: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(25), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    bed_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    area: Mapped["Area | None"] = relationship("Area", lazy="joined")
    territory: Mapped["Territory | None"] = relationship("Territory", lazy="joined")
    hospital_doctors: Mapped[list["HospitalDoctor"]] = relationship(
        "HospitalDoctor", back_populates="hospital", cascade="all, delete-orphan"
    )


class HospitalDoctor(Base, StandardAuditMixin):
    """Many-to-many relationship mapping doctors to hospitals with primary flag."""

    __tablename__ = "hospital_doctors"

    hospital_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("hospitals.id", ondelete="CASCADE"), nullable=False, index=True
    )
    doctor_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("doctors.id", ondelete="CASCADE"), nullable=False, index=True
    )
    department: Mapped[str | None] = mapped_column(String(100), nullable=True)
    visiting_hours: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (UniqueConstraint("hospital_id", "doctor_id", name="uq_hospital_doctor"),)

    hospital: Mapped[Hospital] = relationship("Hospital", back_populates="hospital_doctors")
    doctor: Mapped["Doctor"] = relationship("Doctor", back_populates="hospital_doctors")


class Doctor(Base, StandardAuditMixin):
    """Doctor customer entity."""

    __tablename__ = "doctors"

    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    qualification: Mapped[str | None] = mapped_column(String(100), nullable=True)
    specialization: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    category: Mapped[str] = mapped_column(String(50), default="A", nullable=False, index=True)
    phone: Mapped[str | None] = mapped_column(String(25), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    clinic_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    anniversary_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    area: Mapped["Area | None"] = relationship("Area", lazy="joined")
    territory: Mapped["Territory | None"] = relationship("Territory", lazy="joined")
    hospital_doctors: Mapped[list[HospitalDoctor]] = relationship(
        "HospitalDoctor", back_populates="doctor", cascade="all, delete-orphan"
    )


class Chemist(Base, StandardAuditMixin):
    """Chemist / Pharmacy customer entity."""

    __tablename__ = "chemists"

    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    shop_name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    contact_person: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(25), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dl_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gstin: Mapped[str | None] = mapped_column(String(50), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)

    area: Mapped["Area | None"] = relationship("Area", lazy="joined")
    territory: Mapped["Territory | None"] = relationship("Territory", lazy="joined")


class Stockist(Base, StandardAuditMixin):
    """Stockist / Distributor customer entity."""

    __tablename__ = "stockists"

    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    agency_name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    contact_person: Mapped[str | None] = mapped_column(String(100), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(25), nullable=True)
    email: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dl_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gstin: Mapped[str | None] = mapped_column(String(50), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("areas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    territory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("territories.id", ondelete="SET NULL"), nullable=True, index=True
    )
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    credit_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)

    area: Mapped["Area | None"] = relationship("Area", lazy="joined")
    territory: Mapped["Territory | None"] = relationship("Territory", lazy="joined")


def _active_where(column: str) -> object:
    return text(f"is_active = 1 AND {column} IS NOT NULL")


class CustomerAssignment(Base, StandardAuditMixin):
    """Who a Doctor/Chemist/Stockist is assigned to (MR or Manager), with full history.

    ``is_active`` = the CURRENT assignment (at most one per customer, enforced by filtered unique indexes);
    a closed row keeps ``unassigned_at``/``unassigned_by``. Rows are never deleted. ``created_by`` on the
    customer tables stays the original creator and is never touched by an assignment.
    """

    __tablename__ = "customer_assignments"
    __table_args__ = (
        CheckConstraint(
            "(customer_type = 'DOCTOR' AND doctor_id IS NOT NULL AND chemist_id IS NULL AND stockist_id IS NULL)"
            " OR (customer_type = 'CHEMIST' AND chemist_id IS NOT NULL AND doctor_id IS NULL AND stockist_id IS NULL)"
            " OR (customer_type = 'STOCKIST' AND stockist_id IS NOT NULL AND doctor_id IS NULL AND chemist_id IS NULL)",
            name="CK_ca_one_customer",
        ),
        CheckConstraint(
            "(is_active = 1 AND unassigned_at IS NULL AND unassigned_by IS NULL)"
            " OR (is_active = 0 AND unassigned_at IS NOT NULL)",
            name="CK_ca_state",
        ),
        CheckConstraint("assignment_source IN ('ADMIN','ON_CREATE')", name="CK_ca_source"),
        CheckConstraint("is_deleted = 0", name="CK_ca_not_deleted"),
        Index("UX_ca_active_doctor", "doctor_id", unique=True,
              sqlite_where=_active_where("doctor_id"), mssql_where=_active_where("doctor_id")),
        Index("UX_ca_active_chemist", "chemist_id", unique=True,
              sqlite_where=_active_where("chemist_id"), mssql_where=_active_where("chemist_id")),
        Index("UX_ca_active_stockist", "stockist_id", unique=True,
              sqlite_where=_active_where("stockist_id"), mssql_where=_active_where("stockist_id")),
        Index("IX_ca_employee_active", "employee_id", "is_active"),
        Index("IX_ca_doctor_hist", "doctor_id", sqlite_where=text("doctor_id IS NOT NULL"),
              mssql_where=text("doctor_id IS NOT NULL")),
        Index("IX_ca_chemist_hist", "chemist_id", sqlite_where=text("chemist_id IS NOT NULL"),
              mssql_where=text("chemist_id IS NOT NULL")),
        Index("IX_ca_stockist_hist", "stockist_id", sqlite_where=text("stockist_id IS NOT NULL"),
              mssql_where=text("stockist_id IS NOT NULL")),
        # the table has a guard trigger (trg_customer_assignments_guard); SQL Server rejects INSERT ... OUTPUT on it
        {"implicit_returning": False},
    )

    customer_type: Mapped[str] = mapped_column(String(20), nullable=False)
    doctor_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("doctors.id"), nullable=True)
    chemist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("chemists.id"), nullable=True)
    stockist_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("stockists.id"), nullable=True)
    employee_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    assigned_by: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unassigned_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    assignment_source: Mapped[str] = mapped_column(String(20), default="ADMIN", nullable=False)
    notes: Mapped[str | None] = mapped_column(String(500), nullable=True)
