

"""Attendance business logic service."""

from datetime import date, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.locking import lock_user
from app.core.timezone import format_ist, ist_today, to_ist
from app.core.visibility import resolve_record_scope
from app.modules.attendance.models import Attendance
from app.modules.attendance.repository import AttendanceRepository
from app.modules.attendance.schemas import (
    AttendanceCheckInRequest,
    AttendanceCheckOutRequest,
    AttendanceResponse,
)
from app.modules.audit.service import AuditService
from app.modules.security import events as sec_events
from app.modules.security.events import SecurityEventService
from app.modules.security.gps import GpsRiskEngine
from app.modules.security.guard import enforce_device_posture
from app.modules.settings.service import SettingsService
from app.modules.users.models import User

# A forgotten punch-out is only chased this far back, so very old open records do not block anyone.
PENDING_PUNCH_OUT_LOOKBACK_DAYS = 7
PREVIOUS_PUNCH_OUT_PENDING = "PREVIOUS_PUNCH_OUT_PENDING"


class AttendanceService:
    """Service enforcing BR-02 (one check-in per day, check-out only after check-in)."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AttendanceRepository(db)

    def _map_response(self, record: Attendance | None, user: User | None = None) -> AttendanceResponse | None:
        if not record:
            return None
        res = AttendanceResponse.model_validate(record)
        u = user or (record.user if hasattr(record, "user") else None)
        if u:
            res.user_name = u.full_name
            res.employee_code = u.employee_code
        return res

    # A queued punch sent within this long is treated as live (normal network delay, retries).
    LIVE_GRACE = timedelta(seconds=60)

    def _punch_time(self, payload: AttendanceCheckInRequest | AttendanceCheckOutRequest) -> datetime:
        """When the punch really happened (naive UTC, like the stored times).

        Live punches use the server clock. A punch queued offline is dated server time minus the wait the phone
        measured with its monotonic clock, so changing the phone's date/time cannot move it. The phone's own
        clock is only used when it restarted meanwhile (``clock_trusted`` false); such punches are flagged."""
        now = datetime.utcnow()
        off = payload.offline
        if off is None or timedelta(milliseconds=off.queued_ms) <= self.LIVE_GRACE:
            return now
        max_hours = get_settings().OFFLINE_PUNCH_MAX_HOURS
        if off.queued_ms > max_hours * 3_600_000:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"This offline punch is older than {max_hours} hours and can no longer be synced. "
                       "Ask your manager to correct your attendance.",
                headers={"X-Error-Code": "OFFLINE_PUNCH_TOO_OLD"},
            )
        return now - timedelta(milliseconds=off.queued_ms)

    def _log_offline(self, user: User, kind: str, payload, at: datetime) -> None:
        off = payload.offline
        if off is None or at >= datetime.utcnow() - self.LIVE_GRACE:
            return
        minutes = round(off.queued_ms / 60_000)
        SecurityEventService.record(
            self.db,
            sec_events.OFFLINE_PUNCH,
            risk="LOW" if off.clock_trusted else "MEDIUM",
            user_id=user.id,
            description=(
                f"{'Punch-in' if kind == 'ATTENDANCE_IN' else 'Punch-out'} made offline at "
                f"{format_ist(at, '%d %b %I:%M %p')} IST and synced {minutes} min later"
                + ("" if off.clock_trusted else "; the phone restarted meanwhile, so the time comes from the phone clock")
            ),
            metadata={"kind": kind, "queued_ms": off.queued_ms, "clock_trusted": off.clock_trusted},
        )

    def _enforce_gps(
        self,
        user: User,
        kind: str,
        payload: AttendanceCheckInRequest | AttendanceCheckOutRequest,
        at: datetime | None = None,
    ) -> None:
        """Run the GPS risk engine; persist the evidence and reject the request when it is blocked."""
        mock_blocked = False
        if payload.mock_location_flag:
            action = (
                SettingsService(self.db).get_setting_value("gps.mock_location_action", "FLAG").upper().strip()
            )
            mock_blocked = action == "BLOCK"
        decision = GpsRiskEngine(self.db).evaluate(
            user,
            kind=kind,
            latitude=payload.latitude,
            longitude=payload.longitude,
            accuracy_m=payload.accuracy,
            mock_flag=payload.mock_location_flag,
            client_timestamp=payload.location_timestamp,
            provider=payload.location_provider,
            mock_blocked_by_setting=mock_blocked,
            entity_type="Attendance",
            at=at,
        )
        # Evidence and security events are kept even when the submission is refused
        self.db.commit()
        if decision.blocked:
            detail = (
                "Location could not be verified. Turn off mock/fake location apps and try again."
                if "MOCK_LOCATION" in decision.reasons
                else "Location could not be verified. Move to an open area with a clear GPS signal and retry."
            )
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=detail,
                headers={"X-Error-Code": "GPS_REJECTED"},
            )

    def get_today_attendance(self, user: User) -> AttendanceResponse | None:
        """Fetch today's attendance for the logged-in user."""
        # IST, like check-in/check-out: the server clock may be UTC, which is "yesterday" until 05:30 IST.
        today = ist_today()
        record = self.repo.get_by_date(user.id, today)
        return self._map_response(record, user)

    def _pending_previous(self, user_id: int) -> Attendance | None:
        """The user's latest attendance before today, when it has a punch-in but no punch-out (recent days only)."""
        today = ist_today()
        last = (
            self.db.query(Attendance)
            .filter(
                Attendance.user_id == user_id,
                Attendance.date < today,
                Attendance.date >= today - timedelta(days=PENDING_PUNCH_OUT_LOOKBACK_DAYS),
            )
            .order_by(Attendance.date.desc())
            .first()
        )
        return last if last is not None and last.check_in_time and not last.check_out_time else None

    def get_pending_punch_out(self, user: User) -> AttendanceResponse | None:
        """A previous day's attendance that still needs a punch-out (shown as a popup in the app)."""
        record = self._pending_previous(user.id)
        return self._map_response(record, user) if record else None

    def punch_out_previous_day(self, payload: AttendanceCheckOutRequest, user: User) -> AttendanceResponse:
        """Punch out for a previous day the user forgot to close.

        The punch-out time is the real time the user does it now; nothing is back-dated. The day is marked as a
        late punch-out and its work duration is left empty, because when the work really ended is not known."""
        lock_user(self.db, user.id)
        record = self._pending_previous(user.id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="There is no pending punch-out from a previous day.",
            )
        enforce_device_posture(self.db, user, "Attendance check-out")
        now = datetime.utcnow()
        self._enforce_gps(user, "ATTENDANCE_OUT", payload, at=now)
        note = f"Late punch-out: made on {format_ist(now, '%d %b %Y %I:%M %p')} IST (forgotten the day before)."
        attendance = self.repo.record_check_out(
            attendance=record,
            check_out_time=now,
            latitude=payload.latitude,
            longitude=payload.longitude,
            accuracy=payload.accuracy,
            address=payload.address,
            mock_flag=payload.mock_location_flag,
            remarks="\n".join(r for r in (payload.remarks, note) if r),
        )
        attendance.total_work_minutes = None  # the real end of that working day is unknown
        AuditService.record(
            self.db,
            user_id=user.id,
            module="ATTENDANCE",
            action="UPDATE",
            entity_type="Attendance",
            entity_id=str(attendance.id),
            summary=f"Late punch-out for {attendance.date:%d %b %Y} by {user.full_name}, "
                    f"made on {format_ist(now, '%d %b %Y %I:%M %p')} IST",
            channel="MOBILE",
        )
        self.db.commit()
        self.db.refresh(attendance)
        res = self._map_response(attendance, user)
        if not res:
            raise HTTPException(status_code=500, detail="Failed to map attendance")
        return res

    def check_in(self, payload: AttendanceCheckInRequest, user: User) -> AttendanceResponse:
        """Record morning check-in with GPS validation."""
        lock_user(self.db, user.id)  # one check-in per day even under parallel requests

        # Idempotency check with client_uuid (an offline punch is retried until the server confirms it)
        if payload.client_uuid:
            existing_uuid = self.repo.get_by_client_uuid(payload.client_uuid, user.id)
            if existing_uuid:
                mapped = self._map_response(existing_uuid, user)
                if mapped:
                    return mapped

        punch_at = self._punch_time(payload)
        # An offline punch belongs to the day it was made, not the day it reached the server.
        target_date = payload.date if payload.date and payload.offline is None else to_ist(punch_at).date()

        # Check existing attendance for target date (BR-02)
        existing = self.repo.get_by_date(user.id, target_date)
        if existing and existing.check_in_time:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Attendance check-in already recorded for {target_date}.",
            )

        # A previous day must be closed first (one open attendance at a time)
        pending = self._pending_previous(user.id)
        if pending is not None and pending.date < target_date:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Your punch-out for {pending.date:%d %b %Y} is pending. "
                       "Please punch out for that day before starting today's attendance.",
                headers={"X-Error-Code": PREVIOUS_PUNCH_OUT_PENDING},
            )

        # The server, not the client, decides which day a check-in belongs to
        today = ist_today()
        if target_date > today or target_date < today - timedelta(days=1):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Attendance can only be recorded for today (or yesterday for late offline sync).",
            )

        # Device posture (blocked device, Developer Options, root, emulator) and GPS plausibility
        enforce_device_posture(self.db, user, "Attendance check-in")
        self._enforce_gps(user, "ATTENDANCE_IN", payload, at=punch_at)
        # The GPS evidence was committed above, which ended the row lock: take it again and re-check, so a
        # double tap or a network retry that waited on the lock cannot create a second row for the same day.
        lock_user(self.db, user.id)
        if payload.client_uuid:
            replay = self.repo.get_by_client_uuid(payload.client_uuid, user.id)
            if replay:
                mapped = self._map_response(replay, user)
                if mapped:
                    return mapped
        again = self.repo.get_by_date(user.id, target_date)
        if again and again.check_in_time:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Attendance check-in already recorded for {target_date}.",
            )

        now = punch_at
        self._log_offline(user, "ATTENDANCE_IN", payload, now)
        attendance = self.repo.create_check_in(
            user_id=user.id,
            target_date=target_date,
            check_in_time=now,
            latitude=payload.latitude,
            longitude=payload.longitude,
            accuracy=payload.accuracy,
            address=payload.address,
            mock_flag=payload.mock_location_flag,
            remarks=payload.remarks,
            client_uuid=payload.client_uuid,
        )
        AuditService.record(
            self.db,
            user_id=user.id,
            module="ATTENDANCE",
            action="CREATE",
            entity_type="Attendance",
            entity_id=str(attendance.id),
            summary=f"Check-in recorded for {user.full_name} at {format_ist(now, '%I:%M:%S %p')} IST (mock={payload.mock_location_flag})",
            channel="MOBILE",
        )
        try:
            self.db.commit()
        except IntegrityError:  # uq_attendances_user_date: a parallel request won the race
            self.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Attendance check-in already recorded for {target_date}.",
            ) from None
        self.db.refresh(attendance)
        res = self._map_response(attendance, user)
        if not res:
            raise HTTPException(status_code=500, detail="Failed to map attendance")
        return res

    def check_out(self, payload: AttendanceCheckOutRequest, user: User) -> AttendanceResponse:
        """Record end-of-day check-out."""
        lock_user(self.db, user.id)  # two check-outs at once must not both write
        punch_at = self._punch_time(payload)
        # An offline punch-out belongs to the day it was made (23:50 synced at 00:10 closes yesterday).
        today = to_ist(punch_at).date()
        existing = self.repo.get_by_date(user.id, today)
        if not existing or not existing.check_in_time:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot check out without checking in first.",
            )

        if existing.check_out_time:
            # Return already finalized record idempotently
            mapped = self._map_response(existing, user)
            if mapped:
                return mapped

        if punch_at < existing.check_in_time:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="The punch-out time is before the punch-in time.",
            )

        enforce_device_posture(self.db, user, "Attendance check-out")
        self._enforce_gps(user, "ATTENDANCE_OUT", payload, at=punch_at)
        # The GPS commit ended the lock: take it again; if a parallel check-out finished meanwhile, return it.
        lock_user(self.db, user.id)
        self.db.refresh(existing)
        if existing.check_out_time:
            mapped = self._map_response(existing, user)
            if mapped:
                return mapped

        now = punch_at
        self._log_offline(user, "ATTENDANCE_OUT", payload, now)
        attendance = self.repo.record_check_out(
            attendance=existing,
            check_out_time=now,
            latitude=payload.latitude,
            longitude=payload.longitude,
            accuracy=payload.accuracy,
            address=payload.address,
            mock_flag=payload.mock_location_flag,
            remarks=payload.remarks,
        )
        self.db.commit()
        self.db.refresh(attendance)
        res = self._map_response(attendance, user)
        if not res:
            raise HTTPException(status_code=500, detail="Failed to map attendance")
        return res

    def list_history(
        self,
        current_user: User,
        user_id: int | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[AttendanceResponse]:
        """Fetch attendance log with role-based scoping."""
        effective_user_id, allowed_ids = resolve_record_scope(self.db, current_user, user_id)

        records = self.repo.list_history(
            user_id=effective_user_id,
            start_date=start_date,
            end_date=end_date,
            skip=skip,
            limit=limit,
            user_ids=allowed_ids,
        )
        responses: list[AttendanceResponse] = []
        for r in records:
            res = AttendanceResponse.model_validate(r)
            if r.user:
                res.user_name = r.user.full_name
                res.employee_code = r.user.employee_code
            responses.append(res)
        return responses
