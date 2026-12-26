"""App Release (Android / Admin Web) & What's New SQLAlchemy ORM models."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UnicodeText,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import StandardAuditMixin

PLATFORM_ANDROID = "ANDROID"
PLATFORM_WEB = "WEB"

STATUS_DRAFT = "DRAFT"
STATUS_PUBLISHED = "PUBLISHED"
STATUS_DEACTIVATED = "DEACTIVATED"  # withdrawn (for example a faulty build); may be published again
STATUS_RETIRED = "RETIRED"  # end of life; final

UPDATE_OPTIONAL = "OPTIONAL"
UPDATE_MANDATORY = "MANDATORY"


class AppRelease(Base, StandardAuditMixin):
    """A release of the Android app or the Admin Web, or an older plain "What's New" note.

    Rows with ``platform`` NULL are the notes written before version management existed. They stay as read-only
    history and never take part in version checks. For managed rows ``status`` is the truth and ``is_published``
    mirrors it (``PUBLISHED`` only), so the older ``/releases`` reads keep working.
    """

    __tablename__ = "app_releases"
    __table_args__ = (
        # A versionCode is never reused, whatever happened to the release that carried it.
        Index(
            "ux_app_releases_platform_version_code",
            "platform",
            "version_code",
            unique=True,
            mssql_where=text("version_code IS NOT NULL"),
            sqlite_where=text("version_code IS NOT NULL"),
        ),
    )

    version: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    release_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    release_type: Mapped[str] = mapped_column(String(30), default="WEB_UPDATE", nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    highlights_json: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    target_audience: Mapped[str] = mapped_column(String(30), default="ALL", nullable=False)
    is_published: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    # Old notes only. The app is updated by Google Play; managed releases never carry an APK link.
    apk_download_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Version management (NULL on old notes)
    platform: Mapped[str | None] = mapped_column(String(20), nullable=True)
    version_code: Mapped[int | None] = mapped_column(Integer, nullable=True)  # Android versionCode
    build_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # Admin Web build
    status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    update_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class AppVersionPolicy(Base, StandardAuditMixin):
    """The one live version policy of a platform. Its row is also the lock that serializes release changes."""

    __tablename__ = "app_version_policies"

    platform: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    latest_release_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("app_releases.id", name="fk_app_version_policies_latest_release_id"), nullable=True
    )
    # Installed versionCodes below this are unsupported (Android only)
    minimum_version_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Whether clients may prompt for optional updates
    notify_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
