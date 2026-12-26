"""Authentication and session ORM models."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.mixins import StandardAuditMixin

if TYPE_CHECKING:
    from app.modules.users.models import User


class RefreshToken(Base, StandardAuditMixin):
    """Persisted refresh tokens with rotation and token family support."""

    __tablename__ = "refresh_tokens"
    # Database-level one-session guarantee: a user can hold at most ONE unrevoked device-bound refresh token at any
    # moment, so two simultaneous logins can never both succeed. Every new login is device-bound, on phones and in
    # browsers; only sessions from before that rule have no device_id. (The index name predates browsers.)
    __table_args__ = (
        Index(
            "uq_refresh_tokens_one_active_mobile",
            "user_id",
            unique=True,
            sqlite_where=text("is_revoked = 0 AND device_id IS NOT NULL"),
            mssql_where=text("is_revoked = 0 AND device_id IS NOT NULL"),
        ),
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    family_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    replaced_by_token_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    # Session metadata (one refresh-token family == one login session)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="refresh_tokens")
