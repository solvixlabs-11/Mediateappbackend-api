"""Master data SQLAlchemy ORM models."""

from typing import ClassVar

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import StandardAuditMixin


class MasterItem(Base, StandardAuditMixin):
    """Generic business master item (Specializations, Categories, Priorities, etc.)."""

    __tablename__ = "master_items"

    type: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_provisional: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (UniqueConstraint("type", "code", name="uq_master_items_type_code"),)


class _NamedMasterMixin:
    """Columns shared by the dedicated simple masters (code, name, description, sort order)."""

    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Lets these rows serialise through the same response schema as MasterItem.
    type: ClassVar[str]
    is_provisional: ClassVar[bool] = False


class Designation(Base, StandardAuditMixin, _NamedMasterMixin):
    """Designation master (ADMIN, MR, ZBM ...). Own table: ``designations``."""

    __tablename__ = "designations"
    type: ClassVar[str] = "DESIGNATION"


class Qualification(Base, StandardAuditMixin, _NamedMasterMixin):
    """Doctor qualification master. Own table: ``qualifications``."""

    __tablename__ = "qualifications"
    type: ClassVar[str] = "QUALIFICATION"


class Specialization(Base, StandardAuditMixin, _NamedMasterMixin):
    """Doctor specialization master. Own table: ``specializations``."""

    __tablename__ = "specializations"
    type: ClassVar[str] = "SPECIALIZATION"


# master type -> dedicated table model. Every other type stays in the generic ``master_items`` table.
DEDICATED_MASTERS: dict[str, type] = {
    "DESIGNATION": Designation,
    "QUALIFICATION": Qualification,
    "SPECIALIZATION": Specialization,
}


class TerritoryMaster(Base, StandardAuditMixin):
    """Territory Master list (Code, Name, Remarks, Is Pool, Ref. Unique Code). Own table."""

    __tablename__ = "territory_masters"

    code: Mapped[str] = mapped_column(String(50), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False, index=True)
    remarks: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_pool: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ref_unique_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class State(Base, StandardAuditMixin):
    """State / Province entity."""

    __tablename__ = "states"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(10), unique=True, nullable=False, index=True)

    cities: Mapped[list["City"]] = relationship(
        "City", back_populates="state", cascade="all, delete-orphan"
    )


class District(Base, StandardAuditMixin):
    """District under a State (State -> District -> City -> Area)."""

    __tablename__ = "districts"

    state_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("states.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    lgd_code: Mapped[str | None] = mapped_column(String(10), nullable=True)

    __table_args__ = (UniqueConstraint("state_id", "name", name="uq_districts_state_name"),)


class City(Base, StandardAuditMixin):
    """City / District entity under a State."""

    __tablename__ = "cities"

    state_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("states.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Nullable: existing cities are linked to a District later by an approved data step.
    district_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("districts.id", name="fk_cities_district_id_districts"), nullable=True, index=True
    )

    state: Mapped[State] = relationship("State", back_populates="cities")
    areas: Mapped[list["Area"]] = relationship(
        "Area", back_populates="city", cascade="all, delete-orphan"
    )


class Area(Base, StandardAuditMixin):
    """Locality / Area under a City."""

    __tablename__ = "areas"

    city_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)

    city: Mapped[City] = relationship("City", back_populates="areas")
