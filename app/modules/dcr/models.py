"""Daily Call Report (DCR), Pre-call Planning, Post-call Analysis, and Follow-up ORM models."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class PlannedVisit(Base):
    """Pre-call planned visit for a customer."""

    __tablename__ = "planned_visits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    plan_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    customer_type: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # DOCTOR, CHEMIST, HOSPITAL, STOCKIST

    doctor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    chemist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chemists.id", ondelete="SET NULL"), nullable=True, index=True
    )
    hospital_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hospitals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    stockist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("stockists.id", ondelete="SET NULL"), nullable=True, index=True
    )

    priority: Mapped[str] = mapped_column(String(50), default="MEDIUM")
    visit_purpose: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(50), default="PLANNED", index=True
    )  # PLANNED, COMPLETED, MISSED, CANCELLED
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_uuid: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Soft Delete Audit Columns (Wave W7)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deletion_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    deletion_token: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)

    # Relationships
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])  # type: ignore # noqa: F821
    doctor: Mapped["Doctor"] = relationship("Doctor", foreign_keys=[doctor_id])  # type: ignore # noqa: F821
    chemist: Mapped["Chemist"] = relationship("Chemist", foreign_keys=[chemist_id])  # type: ignore # noqa: F821
    hospital: Mapped["Hospital"] = relationship("Hospital", foreign_keys=[hospital_id])  # type: ignore # noqa: F821
    stockist: Mapped["Stockist"] = relationship("Stockist", foreign_keys=[stockist_id])  # type: ignore # noqa: F821


class DcrVisit(Base):
    """Daily Call Report visit record with geofencing and call details."""

    __tablename__ = "dcr_visits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    dcr_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    customer_type: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # DOCTOR, CHEMIST, HOSPITAL, STOCKIST

    doctor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    chemist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chemists.id", ondelete="SET NULL"), nullable=True, index=True
    )
    hospital_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hospitals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    stockist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("stockists.id", ondelete="SET NULL"), nullable=True, index=True
    )
    planned_visit_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("planned_visits.id", ondelete="SET NULL"), nullable=True, index=True
    )

    visit_type: Mapped[str] = mapped_column(
        String(50), default="INDEPENDENT"
    )  # INDEPENDENT, JOINT_WITH_MANAGER, HOSPITAL_OPD
    call_purpose: Mapped[str | None] = mapped_column(
        String(20), nullable=True, index=True
    )  # GROUP, REGULAR, REMINDER (null on visits recorded before the field existed)
    joint_manager_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    call_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    call_duration_minutes: Mapped[int] = mapped_column(Integer, default=15)

    # GPS & Server Geofence fields (BR-04, BR-05, BR-13)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance_to_customer_meters: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_geofence_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    geofence_radius_meters: Mapped[float] = mapped_column(Float, default=200.0)
    is_mock_location: Mapped[bool] = mapped_column(Boolean, default=False)

    remarks: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(
        String(50), default="SUBMITTED", index=True
    )  # DRAFT, SUBMITTED, APPROVED, REJECTED
    client_uuid: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Monthly Tour Plan tags, set when the visit is recorded (migration x8f9a0b1c2d3). All NULL on visits recorded
    # before then. ``is_off_plan`` NULL = not evaluated (Admin, hospital, older visits); the reason uses the same
    # codes as Tour Plan enforcement (NO_APPROVED_PLAN, NOT_WORKING_DAY, AREA_NOT_AUTHORISED,
    # CUSTOMER_AREA_MISSING, TOUR_AREA_MISMATCH). Tagging never blocks a visit; only enforcement (setting) does.
    plan_entry_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tp_plan_entries.id", name="fk_dcr_visits_plan_entry_id"), nullable=True, index=True
    )
    visit_area_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("areas.id", name="fk_dcr_visits_visit_area_id"), nullable=True, index=True
    )
    is_off_plan: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    off_plan_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # An off-plan visit covered by the employee's deviation for that day (pending or approved), migration y9a0b1c2d3e4
    deviation_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("route_deviations.id", name="fk_dcr_visits_deviation_id"), nullable=True, index=True
    )

    # Soft Delete Audit Columns (Wave W7)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deletion_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    deletion_token: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)

    # Relationships
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])  # type: ignore # noqa: F821
    doctor: Mapped["Doctor"] = relationship("Doctor", foreign_keys=[doctor_id])  # type: ignore # noqa: F821
    chemist: Mapped["Chemist"] = relationship("Chemist", foreign_keys=[chemist_id])  # type: ignore # noqa: F821
    hospital: Mapped["Hospital"] = relationship("Hospital", foreign_keys=[hospital_id])  # type: ignore # noqa: F821
    stockist: Mapped["Stockist"] = relationship("Stockist", foreign_keys=[stockist_id])  # type: ignore # noqa: F821
    post_call_analysis: Mapped["DcrPostCallAnalysis | None"] = relationship(
        "DcrPostCallAnalysis",
        back_populates="dcr_visit",
        uselist=False,
        cascade="all, delete-orphan",
    )
    photo: Mapped["DcrVisitPhoto | None"] = relationship("DcrVisitPhoto", uselist=False, lazy="select")


class DcrVisitPhoto(Base):
    """The one photo taken during a visit. The picture itself is a normal ``files`` row (same storage and access
    rules as every other upload); this row only links it to its visit and keeps where/when it was taken."""

    __tablename__ = "dcr_visit_photos"
    __table_args__ = (
        UniqueConstraint("dcr_visit_id", name="uq_dcr_visit_photos_visit"),
        UniqueConstraint("file_id", name="uq_dcr_visit_photos_file"),
        UniqueConstraint("client_upload_uuid", name="uq_dcr_visit_photos_upload"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, index=True)
    dcr_visit_id: Mapped[int] = mapped_column(
        BigInteger().with_variant(Integer, "sqlite"), ForeignKey("dcr_visits.id", ondelete="CASCADE"), nullable=False
    )
    file_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("files.id"), nullable=False)
    uploaded_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    client_upload_uuid: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_accuracy: Mapped[float | None] = mapped_column(Float, nullable=True)
    address_text: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)


class DcrPostCallAnalysis(Base):
    """Post-call analysis recording customer response, prescription commitment, and follow-up."""

    __tablename__ = "dcr_post_call_analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    dcr_visit_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dcr_visits.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    call_outcome: Mapped[str] = mapped_column(
        String(50), default="HIGHLY_INTERESTED"
    )  # HIGHLY_INTERESTED, MODERATE, NOT_INTERESTED, BUSY_RESCHEDULED
    doctor_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    prescription_commitment: Mapped[str] = mapped_column(
        String(50), default="HIGH"
    )  # HIGH, MEDIUM, LOW, NIL
    next_visit_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    follow_up_required: Mapped[bool] = mapped_column(Boolean, default=False)
    follow_up_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    dcr_visit: Mapped["DcrVisit"] = relationship("DcrVisit", back_populates="post_call_analysis")


class FollowUp(Base):
    """Actionable customer follow-up task and reminder."""

    __tablename__ = "follow_ups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    customer_type: Mapped[str] = mapped_column(String(50), nullable=False)

    doctor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("doctors.id", ondelete="SET NULL"), nullable=True, index=True
    )
    chemist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chemists.id", ondelete="SET NULL"), nullable=True, index=True
    )
    hospital_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("hospitals.id", ondelete="SET NULL"), nullable=True, index=True
    )
    stockist_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("stockists.id", ondelete="SET NULL"), nullable=True, index=True
    )
    dcr_visit_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("dcr_visits.id", ondelete="SET NULL"), nullable=True
    )

    due_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    priority: Mapped[str] = mapped_column(String(50), default="MEDIUM")
    status: Mapped[str] = mapped_column(
        String(50), default="PENDING", index=True
    )  # PENDING, COMPLETED, OVERDUE, CANCELLED
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    client_uuid: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )

    # Soft Delete Audit Columns (Wave W7)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    deleted_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    deletion_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    deletion_token: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)

    user: Mapped["User"] = relationship("User", foreign_keys=[user_id])  # type: ignore # noqa: F821
    doctor: Mapped["Doctor"] = relationship("Doctor", foreign_keys=[doctor_id])  # type: ignore # noqa: F821
    chemist: Mapped["Chemist"] = relationship("Chemist", foreign_keys=[chemist_id])  # type: ignore # noqa: F821
    hospital: Mapped["Hospital"] = relationship("Hospital", foreign_keys=[hospital_id])  # type: ignore # noqa: F821
    stockist: Mapped["Stockist"] = relationship("Stockist", foreign_keys=[stockist_id])  # type: ignore # noqa: F821
