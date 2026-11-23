"""User, Role, and Permission SQLAlchemy ORM models."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import StandardAuditMixin, utc_now

if TYPE_CHECKING:
    from app.modules.auth.models import RefreshToken
    from app.modules.territories.models import UserTerritoryAssignment


class Role(Base, StandardAuditMixin):
    """System user role (e.g. ADMIN, MANAGER, MR)."""

    __tablename__ = "roles"

    name: Mapped[str] = mapped_column(String(50), nullable=False)
    code: Mapped[str] = mapped_column(String(30), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    permissions: Mapped[list["Permission"]] = relationship(
        "Permission",
        secondary="role_permissions",
        back_populates="roles",
        lazy="selectin",
    )
    users: Mapped[list["User"]] = relationship("User", back_populates="role")


class Permission(Base, StandardAuditMixin):
    """Granular action permission (e.g. users:read, doctors:write)."""

    __tablename__ = "permissions"

    code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False, index=True)
    module: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)

    roles: Mapped[list[Role]] = relationship(
        "Role",
        secondary="role_permissions",
        back_populates="permissions",
    )


class RolePermission(Base, StandardAuditMixin):
    """Mapping between roles and permissions."""

    __tablename__ = "role_permissions"

    role_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    permission_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("permissions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class User(Base, StandardAuditMixin):
    """User account entity."""

    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    role_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("roles.id"),
        nullable=False,
        index=True,
    )
    force_password_change: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    profile_picture_file_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    role: Mapped[Role] = relationship("Role", back_populates="users", lazy="joined")
    refresh_tokens: Mapped[list["RefreshToken"]] = relationship(
        "RefreshToken",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    territory_assignments: Mapped[list["UserTerritoryAssignment"]] = relationship(
        "UserTerritoryAssignment",
        back_populates="user",
        foreign_keys="UserTerritoryAssignment.user_id",
        lazy="selectin",
    )
    employee_profile: Mapped["EmployeeProfile | None"] = relationship(
        "EmployeeProfile",
        back_populates="user",
        uselist=False,
        lazy="joined",
    )

    @property
    def employee_code(self) -> str:
        """Standardized formatted employee code."""
        return f"EMP-{self.id:04d}"

    @property
    def avatar_url(self) -> str | None:
        """Dynamic profile picture URL if set."""
        return f"/api/v1/files/{self.profile_picture_file_id}" if self.profile_picture_file_id else None

    @property
    def profile_picture_url(self) -> str | None:
        """Alias for avatar URL."""
        return self.avatar_url


class ManagerMRAssignment(Base, StandardAuditMixin):
    """Historical and active assignments of MR to a Manager."""

    __tablename__ = "manager_mr_assignments"

    manager_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    mr_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id"),
        nullable=False,
        index=True,
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    unassigned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class EmployeeProfile(Base):
    """Detailed employee profile matching legacy ERP 3-tab layout."""

    __tablename__ = "employee_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False, index=True
    )
    reg_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    dob: Mapped[str | None] = mapped_column(String(20), nullable=True)
    doj: Mapped[str | None] = mapped_column(String(20), nullable=True)
    delay_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    alt_phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    aadhar_no: Mapped[str | None] = mapped_column(String(50), nullable=True)
    pan_no: Mapped[str | None] = mapped_column(String(50), nullable=True)
    driving_license: Mapped[str | None] = mapped_column(String(50), nullable=True)
    uan_no: Mapped[str | None] = mapped_column(String(50), nullable=True)
    esic_no: Mapped[str | None] = mapped_column(String(50), nullable=True)
    contact_person_name: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Address
    address_line1: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address_line2: Mapped[str | None] = mapped_column(String(255), nullable=True)
    address_line3: Mapped[str | None] = mapped_column(String(255), nullable=True)
    area_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    district: Mapped[str | None] = mapped_column(String(100), nullable=True)
    state_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Bank & Allowance
    bank_account_no: Mapped[str | None] = mapped_column(String(50), nullable=True)
    bank_beneficiary_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    bank_branch: Mapped[str | None] = mapped_column(String(100), nullable=True)
    hq_allowance: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    ex_allowance: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    os_allowance: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    salary: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    mobile_exp: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    internet_exp: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    per_km_rate: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)
    minimum_km: Mapped[float | None] = mapped_column(Float, default=0.0, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="employee_profile", lazy="joined")

