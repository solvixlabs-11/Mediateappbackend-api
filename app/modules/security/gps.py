"""Server-side GPS risk engine.

Client-side mock-location detection can be bypassed on a modified device, so the server independently
checks every reading for physically implausible behaviour (speed, jumps, stale/future timestamps, poor
accuracy, invalid coordinates) and keeps the evidence. In OBSERVE mode suspicious readings are recorded
and flagged but accepted; in ENFORCE mode the hard rules reject the submission. This reduces fraud; it
does not make location spoofing impossible.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.security import events as sec_events
from app.modules.security.events import RISK_ORDER, SecurityEventService
from app.modules.security.models import GpsEvidence
from app.modules.users.models import User

# Reason code -> (risk, hard). "Hard" reasons reject the submission in ENFORCE mode.
RULES: dict[str, tuple[str, bool]] = {
    "INVALID_COORDINATES": ("HIGH", True),
    "MOCK_LOCATION": ("HIGH", True),
    "IMPOSSIBLE_SPEED": ("HIGH", True),
    "TELEPORT": ("HIGH", True),
    "FUTURE_TIMESTAMP": ("HIGH", True),
    "STALE_LOCATION": ("MEDIUM", True),
    "LOW_ACCURACY": ("MEDIUM", True),
    "POOR_ACCURACY": ("LOW", False),
    "ACCURACY_MISSING": ("LOW", False),
    "CLIENT_CLOCK_SKEW": ("MEDIUM", False),
    "DUPLICATE_SUBMISSION": ("MEDIUM", False),
}


@dataclass
class GpsDecision:
    decision: str = "ALLOW"  # ALLOW | FLAG | BLOCK
    risk: str = "LOW"
    reasons: list[str] = field(default_factory=list)
    speed_kmh: float | None = None
    distance_km: float | None = None

    @property
    def blocked(self) -> bool:
        return self.decision == "BLOCK"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def valid_coordinates(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None:
        return False
    if any(isinstance(v, float) and (math.isnan(v) or math.isinf(v)) for v in (lat, lon)):
        return False
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    return not (lat == 0 and lon == 0)  # "null island" means no fix


class GpsRiskEngine:
    """Evaluates a reading, persists the evidence and raises security events."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()

    def evaluate(
        self,
        user: User,
        *,
        kind: str,  # ATTENDANCE_IN | ATTENDANCE_OUT | VISIT
        latitude: float | None,
        longitude: float | None,
        accuracy_m: float | None,
        mock_flag: bool,
        client_timestamp: datetime | None = None,
        provider: str | None = None,
        mock_blocked_by_setting: bool = False,
        entity_type: str | None = None,
        at: datetime | None = None,
    ) -> GpsDecision:
        """``at``: when the action happened, if earlier than now (an offline punch synced later); location
        freshness, clock skew and travel speed are judged against that moment instead of the arrival time."""
        s = self.settings
        now = _aware(at) if at is not None else datetime.now(UTC)
        reasons: list[str] = []
        result = GpsDecision()

        if not valid_coordinates(latitude, longitude):
            reasons.append("INVALID_COORDINATES")
        else:
            assert latitude is not None and longitude is not None
            if mock_flag:
                reasons.append("MOCK_LOCATION")

            if accuracy_m is None:
                reasons.append("ACCURACY_MISSING")
            elif accuracy_m > s.GPS_MAX_ACCURACY_M:
                reasons.append("LOW_ACCURACY")
            elif accuracy_m > s.GPS_WARN_ACCURACY_M:
                reasons.append("POOR_ACCURACY")

            if client_timestamp is not None:
                age = (now - _aware(client_timestamp)).total_seconds()
                if age < -s.GPS_MAX_FUTURE_SKEW_SECONDS:
                    reasons.append("FUTURE_TIMESTAMP")
                elif age > s.GPS_CLIENT_TIME_SKEW_SECONDS:
                    reasons.append("CLIENT_CLOCK_SKEW")
                elif age > s.GPS_MAX_AGE_SECONDS:
                    reasons.append("STALE_LOCATION")

            prev = (
                self.db.query(GpsEvidence)
                .filter(
                    GpsEvidence.user_id == user.id,
                    GpsEvidence.latitude.isnot(None),
                    GpsEvidence.decision != "BLOCK",
                )
                .order_by(GpsEvidence.server_timestamp.desc())
                .first()
            )
            if prev is not None and prev.latitude is not None and prev.longitude is not None:
                dist = haversine_km(prev.latitude, prev.longitude, latitude, longitude)
                seconds = max((now - _aware(prev.server_timestamp)).total_seconds(), 1.0)
                speed = dist / seconds * 3600.0
                result.distance_km = round(dist, 3)
                result.speed_kmh = round(speed, 1)
                if dist >= 1.0 and speed > s.GPS_MAX_SPEED_KMH:
                    reasons.append("IMPOSSIBLE_SPEED")
                if dist > s.GPS_JUMP_KM and seconds < s.GPS_JUMP_WINDOW_SECONDS:
                    reasons.append("TELEPORT")
                if (
                    kind.startswith("ATTENDANCE")
                    and prev.kind == kind
                    and seconds < s.GPS_DUPLICATE_WINDOW_SECONDS
                ):
                    reasons.append("DUPLICATE_SUBMISSION")

        reasons = list(dict.fromkeys(reasons))
        result.reasons = reasons
        if reasons:
            result.risk = max((RULES[r][0] for r in reasons), key=lambda x: RISK_ORDER[x])
            hard = any(RULES[r][1] for r in reasons)
            result.decision = "FLAG"
            # Invalid coordinates are never storable; everything else is blocked only when enforcing.
            if "INVALID_COORDINATES" in reasons:
                result.decision = "BLOCK"
            elif hard and s.GPS_ENFORCEMENT_MODE == "ENFORCE":
                result.decision = "BLOCK"
            elif "MOCK_LOCATION" in reasons and mock_blocked_by_setting:
                result.decision = "BLOCK"

        self._persist(
            user,
            kind=kind,
            latitude=latitude,
            longitude=longitude,
            accuracy_m=accuracy_m,
            mock_flag=mock_flag,
            client_timestamp=client_timestamp,
            provider=provider,
            entity_type=entity_type,
            result=result,
        )
        return result

    def attach_entity(self, kind: str, user_id: int, entity_type: str, entity_id: int) -> None:
        """Link the latest evidence row of this kind to the record it produced."""
        row = (
            self.db.query(GpsEvidence)
            .filter(GpsEvidence.user_id == user_id, GpsEvidence.kind == kind)
            .order_by(GpsEvidence.id.desc())
            .first()
        )
        if row and row.entity_id is None:
            row.entity_type = entity_type
            row.entity_id = entity_id

    def _persist(
        self,
        user: User,
        *,
        kind: str,
        latitude: float | None,
        longitude: float | None,
        accuracy_m: float | None,
        mock_flag: bool,
        client_timestamp: datetime | None,
        provider: str | None,
        entity_type: str | None,
        result: GpsDecision,
    ) -> None:
        device_id = getattr(user, "session_device_id", None)
        ip = getattr(user, "request_ip", None)
        request_id = getattr(user, "request_id", None)
        valid = valid_coordinates(latitude, longitude)
        self.db.add(
            GpsEvidence(
                user_id=user.id,
                device_id=device_id,
                kind=kind,
                entity_type=entity_type,
                latitude=latitude if valid else None,
                longitude=longitude if valid else None,
                accuracy_m=accuracy_m,
                client_timestamp=client_timestamp,
                server_timestamp=datetime.now(UTC),
                mock_flag=mock_flag,
                provider=(provider or None) and provider[:30],
                speed_kmh=result.speed_kmh,
                distance_km=result.distance_km,
                decision=result.decision,
                risk_level=result.risk,
                reasons=",".join(result.reasons)[:500] or None,
                ip_address=ip,
                request_id=request_id,
            )
        )
        if result.reasons:
            if "MOCK_LOCATION" in result.reasons:
                event_type = sec_events.MOCK_LOCATION
            else:
                event_type = sec_events.GPS_REJECTED if result.blocked else sec_events.GPS_SUSPICIOUS
            SecurityEventService.record(
                self.db,
                event_type,
                risk=result.risk,
                user_id=user.id,
                device_id=device_id,
                ip_address=ip,
                request_id=request_id,
                description=f"GPS {result.decision.lower()} for {kind}: {', '.join(result.reasons)}",
                metadata={
                    "kind": kind,
                    "decision": result.decision,
                    "speed_kmh": result.speed_kmh,
                    "distance_km": result.distance_km,
                    "accuracy_m": accuracy_m,
                },
            )
        self.db.flush()
