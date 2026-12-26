"""Version management: release lifecycle, version policy, version check and adoption.

Lifecycle: DRAFT -> PUBLISHED -> DEACTIVATED (may be published again) / RETIRED (final). Nothing is ever deleted.

Every change locks the platform's policy row first and commits once, together with its audit entry. A failure
therefore leaves release, policy and audit trail exactly as they were, and two Admins cannot interleave.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.rbac import ADMIN_ROLES
from app.core.timezone import ist_today
from app.modules.audit.service import AuditService
from app.modules.releases.models import (
    PLATFORM_ANDROID,
    PLATFORM_WEB,
    STATUS_DEACTIVATED,
    STATUS_DRAFT,
    STATUS_PUBLISHED,
    STATUS_RETIRED,
    UPDATE_MANDATORY,
    AppRelease,
    AppVersionPolicy,
)
from app.modules.releases.version_schemas import (
    AdoptionOut,
    AdoptionRow,
    AdoptionSummary,
    PolicyOut,
    PolicyUpdate,
    ReleaseCreate,
    ReleaseDraft,
    ReleaseOut,
    ReleasePage,
    VersionCheckOut,
    VersionCount,
)
from app.modules.security.guard import DEBUG_BUILD_SUFFIX
from app.modules.security.models import DeviceRegistration
from app.modules.users.models import Role, User

ANDROID_PACKAGE = "com.mediatehealthcare.mrapp"
# Fixed on purpose, not editable: a wrong address here would send every employee to a foreign app or page.
PLAY_STORE_URL = f"https://play.google.com/store/apps/details?id={ANDROID_PACKAGE}"

CHECK_INTERVAL_HOURS = 6
POLICY_VALID_HOURS = 7 * 24

_RELEASE_TYPE = {PLATFORM_ANDROID: "MOBILE_UPDATE", PLATFORM_WEB: "WEB_UPDATE"}
_AUDITED_FIELDS = (
    "platform", "version", "version_code", "build_id", "status", "update_type", "title", "summary", "highlights_json",
)
# SQL Server ignores FOR UPDATE. HOLDLOCK also covers a row that does not exist yet (first use of a platform).
_POLICY_LOCK = "WITH (UPDLOCK, HOLDLOCK)"


def is_admin(user: User) -> bool:
    return bool(user.role and user.role.code in ADMIN_ROLES)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail)


def _version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _notes(release: AppRelease) -> list[str]:
    return json.loads(release.highlights_json) if release.highlights_json else []


def _release_state(release: AppRelease) -> dict[str, Any]:
    return {name: getattr(release, name) for name in _AUDITED_FIELDS}


def _policy_state(policy: AppVersionPolicy) -> dict[str, Any]:
    return {
        "latest_release_id": policy.latest_release_id,
        "minimum_version_code": policy.minimum_version_code,
        "notify_enabled": policy.notify_enabled,
    }


class VersionService:
    def __init__(self, db: Session, user: User) -> None:
        self.db = db
        self.user = user

    # ------------------------------------------------------------------------------------------ helpers

    def _policy(self, platform: str) -> AppVersionPolicy | None:
        return self.db.scalar(select(AppVersionPolicy).where(AppVersionPolicy.platform == platform))

    def _lock_policy(self, platform: str) -> AppVersionPolicy:
        """Hold the platform's policy row until the transaction ends (created on first use)."""
        policy = self.db.scalar(
            select(AppVersionPolicy)
            .where(AppVersionPolicy.platform == platform)
            .with_hint(AppVersionPolicy, _POLICY_LOCK, "mssql")
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if policy is None:
            policy = AppVersionPolicy(platform=platform, notify_enabled=True, created_by=self.user.id)
            self.db.add(policy)
            self.db.flush()
        return policy

    def _get(self, release_id: int) -> AppRelease:
        release = self.db.scalar(
            select(AppRelease).where(
                AppRelease.id == release_id,
                AppRelease.platform.isnot(None),  # old What's New notes are not managed here
                AppRelease.is_deleted == False,  # noqa: E712
            )
        )
        if release is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Release not found")
        return release

    def _get_locked(self, release_id: int) -> tuple[AppRelease, AppVersionPolicy]:
        """The release re-read under its platform's lock, so its status cannot change before the commit."""
        release = self._get(release_id)
        policy = self._lock_policy(release.platform or "")
        self.db.refresh(release)
        return release, policy

    def _latest(self, policy: AppVersionPolicy | None) -> AppRelease | None:
        return self.db.get(AppRelease, policy.latest_release_id) if policy and policy.latest_release_id else None

    def _audit(self, action: str, entity: AppRelease | AppVersionPolicy, summary: str, *,
               before: Any = None, after: Any = None, reason: str | None = None) -> None:
        AuditService.record(
            self.db,
            user_id=self.user.id,
            module="APP_VERSION",
            action=action,
            entity_type=type(entity).__name__,
            entity_id=str(entity.id),
            request_id=getattr(self.user, "request_id", None),
            summary=summary,
            details=f"reason={reason}" if reason else None,
            before=before,
            after=after,
            ip_address=getattr(self.user, "request_ip", None),
        )

    def _flush(self) -> None:
        """Flush early: the unique index is the last word on duplicate versionCodes."""
        try:
            self.db.flush()
        except IntegrityError:
            self.db.rollback()
            raise _conflict("This versionCode is already used by another release") from None

    def _check_content(self, platform: str, data: ReleaseDraft) -> None:
        if platform == PLATFORM_ANDROID:
            if data.version_code is None:
                raise _invalid("version_code is required for an Android release")
            if data.build_id is not None:
                raise _invalid("build_id applies to Admin Web releases only")
        else:
            if data.version_code is not None:
                raise _invalid("version_code applies to Android releases only")
            if data.update_type == UPDATE_MANDATORY:
                raise _invalid("An Admin Web release cannot be mandatory")

    def _check_newer(self, platform: str, version: str, version_code: int | None, exclude_id: int | None) -> None:
        """Refuse duplicates and anything not newer than every version that was ever published."""
        others = self.db.execute(
            select(AppRelease.version, AppRelease.version_code, AppRelease.published_at).where(
                AppRelease.platform == platform, AppRelease.id != (exclude_id or 0)
            )
        ).all()
        if version_code is not None and any(o.version_code == version_code for o in others):
            raise _conflict(f"versionCode {version_code} is already used by another release")
        if platform == PLATFORM_WEB and any(o.version == version for o in others):
            raise _conflict(f"Web version {version} already exists")
        published = [o for o in others if o.published_at is not None]
        if not published:
            return
        if version_code is not None:
            highest = max(o.version_code for o in published)
            if version_code <= highest:
                raise _conflict(f"versionCode must be higher than {highest}, the highest version published so far")
        newest = max((o.version for o in published), key=_version_tuple)
        if _version_tuple(version) < _version_tuple(newest):
            raise _conflict(f"Version {version} is older than {newest}, which was already published")

    def _names(self, releases: list[AppRelease]) -> dict[int, str]:
        ids = {i for r in releases for i in (r.created_by, r.published_by) if i}
        if not ids:
            return {}
        return {row.id: row.full_name for row in self.db.execute(select(User.id, User.full_name).where(User.id.in_(ids)))}

    def _out(self, release: AppRelease, latest_id: int | None, names: dict[int, str] | None = None) -> ReleaseOut:
        out = ReleaseOut(
            id=release.id,
            platform=release.platform,  # type: ignore[arg-type]
            version_name=release.version,
            version_code=release.version_code,
            build_id=release.build_id,
            status=release.status,  # type: ignore[arg-type]
            update_type=release.update_type,  # type: ignore[arg-type]
            title=release.title,
            summary=release.summary,
            release_notes=_notes(release),
            is_latest=release.id == latest_id,
            published_at=release.published_at,
        )
        if is_admin(self.user):
            names = self._names([release]) if names is None else names
            out.created_at, out.updated_at = release.created_at, release.updated_at
            out.created_by, out.published_by = release.created_by, release.published_by
            out.created_by_name = names.get(release.created_by or 0)
            out.published_by_name = names.get(release.published_by or 0)
        return out

    def _policy_out(self, platform: str, policy: AppVersionPolicy | None) -> PolicyOut:
        latest = self._latest(policy)
        return PolicyOut(
            platform=platform,  # type: ignore[arg-type]
            latest_release=self._out(latest, latest.id) if latest else None,
            minimum_version_code=policy.minimum_version_code if policy else None,
            notify_enabled=policy.notify_enabled if policy else True,
            store_url=PLAY_STORE_URL if platform == PLATFORM_ANDROID else None,
            updated_at=policy.updated_at if policy else None,
        )

    # -------------------------------------------------------------------------------------- every user

    def check(self, platform: str, version_code: int | None) -> VersionCheckOut:
        android = platform == PLATFORM_ANDROID
        if android and version_code is None:
            raise _invalid("version_code is required for ANDROID")
        policy = self._policy(platform)
        latest = self._latest(policy)
        minimum = policy.minimum_version_code if policy else None
        state, supported = "NOT_EVALUATED", True
        if android:
            assert version_code is not None
            supported = minimum is None or version_code >= minimum
            if not supported:
                state = "MANDATORY"
            elif latest and latest.version_code and version_code < latest.version_code:
                state = "OPTIONAL"
            else:
                state = "UP_TO_DATE"
        return VersionCheckOut(
            platform=platform,  # type: ignore[arg-type]
            update_status=state,  # type: ignore[arg-type]
            is_supported=supported,
            installed_version_code=version_code if android else None,
            minimum_version_code=minimum,
            latest=self._out(latest, latest.id) if latest else None,
            store_url=PLAY_STORE_URL if android else None,
            notify_enabled=policy.notify_enabled if policy else True,
            check_interval_hours=CHECK_INTERVAL_HOURS,
            policy_valid_hours=POLICY_VALID_HOURS,
        )

    def list_releases(self, platform: str | None, status_: str | None, page: int, page_size: int) -> ReleasePage:
        """Release history. Everyone but an Admin sees published releases only, whatever filter they send."""
        stmt = select(AppRelease).where(AppRelease.platform.isnot(None), AppRelease.is_deleted == False)  # noqa: E712
        if platform:
            stmt = stmt.where(AppRelease.platform == platform)
        if status_:
            stmt = stmt.where(AppRelease.status == status_)
        if not is_admin(self.user):
            stmt = stmt.where(AppRelease.status == STATUS_PUBLISHED)
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = list(
            self.db.scalars(stmt.order_by(AppRelease.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        )
        latest_ids = set(self.db.scalars(select(AppVersionPolicy.latest_release_id)).all())
        names = self._names(rows) if is_admin(self.user) else {}
        items = [self._out(r, r.id if r.id in latest_ids else None, names) for r in rows]
        return ReleasePage(items=items, total=total, page=page, page_size=page_size)

    def get_release(self, release_id: int) -> ReleaseOut:
        release = self._get(release_id)
        if release.status != STATUS_PUBLISHED and not is_admin(self.user):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Release not found")
        policy = self._policy(release.platform or "")
        return self._out(release, policy.latest_release_id if policy else None)

    # -------------------------------------------------------------------------------------- Admin only

    def _apply(self, release: AppRelease, data: ReleaseDraft) -> None:
        release.version = data.version_name
        release.version_code = data.version_code
        release.build_id = data.build_id
        release.update_type = data.update_type
        release.title = data.title
        release.summary = data.summary
        release.highlights_json = json.dumps(data.release_notes, ensure_ascii=False) if data.release_notes else None
        release.updated_by = self.user.id

    def create_draft(self, data: ReleaseCreate) -> ReleaseOut:
        self._check_content(data.platform, data)
        self._lock_policy(data.platform)
        self._check_newer(data.platform, data.version_name, data.version_code, None)
        release = AppRelease(
            platform=data.platform,
            status=STATUS_DRAFT,
            is_published=False,
            release_type=_RELEASE_TYPE[data.platform],
            release_date=ist_today(),
            target_audience="ALL",
            created_by=self.user.id,
        )
        self._apply(release, data)
        self.db.add(release)
        self._flush()
        self._audit("CREATE", release, f"{data.platform} release {release.version} drafted", after=_release_state(release))
        self.db.commit()
        return self._out(release, None)

    def update_draft(self, release_id: int, data: ReleaseDraft) -> ReleaseOut:
        release, _ = self._get_locked(release_id)
        platform = release.platform or ""
        if release.status != STATUS_DRAFT:
            raise _conflict("Only a draft can be edited")
        self._check_content(platform, data)
        self._check_newer(platform, data.version_name, data.version_code, release.id)
        before = _release_state(release)
        self._apply(release, data)
        self._flush()
        self._audit("UPDATE", release, f"{platform} release {release.version} draft edited",
                    before=before, after=_release_state(release))
        self.db.commit()
        return self._out(release, None)

    def publish(self, release_id: int) -> ReleaseOut:
        """Make the release the platform's latest; a MANDATORY one also becomes the minimum supported version."""
        release, policy = self._get_locked(release_id)
        platform = release.platform or ""
        if release.status not in (STATUS_DRAFT, STATUS_DEACTIVATED):
            raise _conflict(f"A {(release.status or '').lower()} release cannot be published")
        if platform == PLATFORM_WEB and not release.build_id:
            raise _invalid("build_id of the deployed web build is required before publishing")
        self._check_newer(platform, release.version, release.version_code, release.id)

        before = {**_release_state(release), "policy": _policy_state(policy)}
        release.status = STATUS_PUBLISHED
        release.is_published = True
        release.published_at = datetime.now(UTC)
        release.published_by = release.updated_by = self.user.id
        release.release_date = ist_today()
        policy.latest_release_id = release.id
        if release.update_type == UPDATE_MANDATORY:
            policy.minimum_version_code = release.version_code
        policy.updated_by = self.user.id
        self.db.flush()
        self._audit("PUBLISH", release, f"{platform} release {release.version} published ({release.update_type})",
                    before=before, after={**_release_state(release), "policy": _policy_state(policy)})
        self.db.commit()
        return self._out(release, release.id)

    def deactivate(self, release_id: int, reason: str) -> ReleaseOut:
        """Withdraw a published release. Clients go back to the newest one still published."""
        release, policy = self._get_locked(release_id)
        platform = release.platform or ""
        if release.status != STATUS_PUBLISHED:
            raise _conflict("Only a published release can be deactivated")
        before = {**_release_state(release), "policy": _policy_state(policy)}
        if policy.latest_release_id == release.id:
            previous = self.db.scalar(
                select(AppRelease)
                .where(
                    AppRelease.platform == platform,
                    AppRelease.status == STATUS_PUBLISHED,
                    AppRelease.id != release.id,
                    AppRelease.is_deleted == False,  # noqa: E712
                )
                # versionCode decides on Android; web versions can only be published in increasing order
                .order_by(AppRelease.version_code.desc(), AppRelease.published_at.desc(), AppRelease.id.desc())
                .limit(1)
            )
            minimum = policy.minimum_version_code
            if minimum is not None and (previous is None or (previous.version_code or 0) < minimum):
                raise _conflict(
                    f"The minimum supported versionCode is {minimum}, which no other published release satisfies. "
                    "Lower or remove the minimum first."
                )
            policy.latest_release_id = previous.id if previous else None
            policy.updated_by = self.user.id
        release.status = STATUS_DEACTIVATED
        release.is_published = False
        release.updated_by = self.user.id
        self.db.flush()
        self._audit("DEACTIVATE", release, f"{platform} release {release.version} deactivated", reason=reason,
                    before=before, after={**_release_state(release), "policy": _policy_state(policy)})
        self.db.commit()
        return self._out(release, policy.latest_release_id)

    def retire(self, release_id: int, reason: str) -> ReleaseOut:
        """End of life, final: also the way to discard a draft without deleting it."""
        release, policy = self._get_locked(release_id)
        if release.status == STATUS_RETIRED:
            raise _conflict("The release is already retired")
        if policy.latest_release_id == release.id:
            raise _conflict("The latest release cannot be retired; publish a newer one or deactivate it first")
        before = _release_state(release)
        release.status = STATUS_RETIRED
        release.is_published = False
        release.updated_by = self.user.id
        self.db.flush()
        self._audit("RETIRE", release, f"{release.platform} release {release.version} retired", reason=reason,
                    before=before, after=_release_state(release))
        self.db.commit()
        return self._out(release, policy.latest_release_id)

    def policies(self) -> list[PolicyOut]:
        return [self._policy_out(p, self._policy(p)) for p in (PLATFORM_ANDROID, PLATFORM_WEB)]

    def update_policy(self, platform: str, data: PolicyUpdate) -> PolicyOut:
        sent = data.model_fields_set
        if not sent & {"minimum_version_code", "notify_enabled"}:
            raise _invalid("Nothing to change: send minimum_version_code or notify_enabled")
        if "notify_enabled" in sent and data.notify_enabled is None:
            raise _invalid("notify_enabled must be true or false")
        if "minimum_version_code" in sent and platform != PLATFORM_ANDROID:
            raise _invalid("A minimum version applies to ANDROID only")
        policy = self._lock_policy(platform)
        before = _policy_state(policy)
        if "minimum_version_code" in sent:
            if data.minimum_version_code is not None:
                latest = self._latest(policy)
                if latest is None or data.minimum_version_code > (latest.version_code or 0):
                    raise _conflict(
                        "The minimum cannot be higher than the latest published versionCode "
                        f"({latest.version_code if latest else 'none published'}): users would have nothing to update to"
                    )
            policy.minimum_version_code = data.minimum_version_code
        if data.notify_enabled is not None:
            policy.notify_enabled = data.notify_enabled
        policy.updated_by = self.user.id
        self.db.flush()
        self._audit("POLICY_UPDATE", policy, f"{platform} version policy changed", reason=data.reason,
                    before=before, after=_policy_state(policy))
        self.db.commit()
        return self._policy_out(platform, policy)

    def adoption(self, *, state: str | None, search: str | None, preview_minimum: int | None,
                 page: int, page_size: int) -> AdoptionOut:
        """Which Android version each active user last reported (their most recently used phone)."""
        policy = self._policy(PLATFORM_ANDROID)
        latest = self._latest(policy)
        latest_code = latest.version_code if latest else None
        minimum = preview_minimum if preview_minimum is not None else (policy.minimum_version_code if policy else None)

        device = DeviceRegistration
        newest = (
            select(
                device.user_id, device.app_version, device.app_version_code, device.security_reported_at,
                func.row_number()
                .over(partition_by=device.user_id, order_by=(device.last_seen_at.desc(), device.id.desc()))
                .label("position"),
            )
            .where(func.lower(device.platform) == "android", device.is_deleted == False)  # noqa: E712
            .subquery()
        )
        active = (User.is_active == True, User.is_deleted == False)  # noqa: E712
        stmt = (
            select(User.id, User.full_name, User.registration_code, Role.code.label("role"),
                   newest.c.app_version, newest.c.app_version_code, newest.c.security_reported_at)
            .join(newest, (newest.c.user_id == User.id) & (newest.c.position == 1))
            .join(Role, Role.id == User.role_id)
            .where(*active)
            .order_by(User.full_name, User.id)
        )

        def state_of(code: int | None) -> str:
            if code is None:
                return "NOT_REPORTED"
            if minimum is not None and code < minimum:
                return "UNSUPPORTED"
            return "OUTDATED" if latest_code is not None and code < latest_code else "UP_TO_DATE"

        rows = [
            AdoptionRow(
                user_id=r.id, user_name=r.full_name, reg_code=r.registration_code, role=r.role,
                version_name=(r.app_version or "").removesuffix(DEBUG_BUILD_SUFFIX) or None,
                version_code=r.app_version_code, last_reported_at=r.security_reported_at,
                state=state_of(r.app_version_code),  # type: ignore[arg-type]
            )
            for r in self.db.execute(stmt)
        ]
        states = Counter(r.state for r in rows)
        versions = Counter((r.version_code, r.version_name) for r in rows)
        user_count = self.db.scalar(select(func.count()).select_from(User).where(*active)) or 0

        needle = (search or "").strip().lower()
        shown = [
            r for r in rows
            if (state is None or r.state == state)
            and (not needle or needle in r.user_name.lower() or needle in (r.reg_code or "").lower())
        ]
        start = (page - 1) * page_size
        return AdoptionOut(
            latest_version_code=latest_code,
            minimum_version_code=minimum,
            summary=AdoptionSummary(
                total_users=len(rows),
                up_to_date=states["UP_TO_DATE"],
                outdated=states["OUTDATED"],
                unsupported=states["UNSUPPORTED"],
                not_reported=states["NOT_REPORTED"],
                users_without_device=user_count - len(rows),
            ),
            versions=[
                VersionCount(version_code=code, version_name=name, users=users)
                for (code, name), users in sorted(
                    versions.items(), key=lambda kv: (kv[0][0] or 0, kv[0][1] or ""), reverse=True
                )
            ],
            items=shown[start:start + page_size],
            total=len(shown),
            page=page,
            page_size=page_size,
        )
