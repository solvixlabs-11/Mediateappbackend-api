"""Application configuration and settings."""

import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_SAMPLE_DB_PASSWORD = "YourStrongPassword123!"  # shipped sample credential, never valid outside development


class Settings(BaseSettings):
    """Global application settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Project metadata
    PROJECT_NAME: str = "MEDIATE360"
    VERSION: str = "0.1.0"
    API_V1_PREFIX: str = "/api/v1"
    # REQUIRED - no default on purpose: a deployment that forgets it must fail to start instead of silently
    # running with development behaviour (open CORS, debug logging, demo data, API docs).
    ENVIRONMENT: Literal["development", "staging", "production"]
    # Resolved in _production_guards: unset => True in development, False elsewhere.
    DEBUG: bool = False
    # Who may see/use a Doctor, Chemist or Stockist.
    #   "both"       - the customers a user created PLUS the ones assigned to them in ``customer_assignments``
    #                  (default; Admin sees all).
    #   "creator"    - only the customers a user created (the rule before assignments existed).
    #   "assignment" - only the customers actively assigned (MR + current Manager).
    CUSTOMER_ACCESS_MODE: Literal["both", "creator", "assignment"] = "both"

    # Server binding
    HOST: str = "0.0.0.0"
    PORT: int = 8000

    # CORS
    ALLOWED_ORIGINS: list[str] | str = ["*"]

    @field_validator("ALLOWED_ORIGINS", mode="after")
    @classmethod
    def assemble_cors_origins(cls, v: list[str] | str) -> list[str]:
        """Ensure ALLOWED_ORIGINS is always returned as a list of strings."""
        if isinstance(v, str):
            v_stripped = v.strip()
            if v_stripped.startswith("[") and v_stripped.endswith("]"):
                try:
                    parsed = json.loads(v_stripped)
                    if isinstance(parsed, list):
                        return [str(i) for i in parsed]
                except Exception:
                    pass
            return [item.strip() for item in v_stripped.split(",") if item.strip()]
        return v

    # Database
    DATABASE_URL: str = (
        "mssql+pyodbc://sa:YourStrongPassword123!@localhost:1433/mediate_mr_db"
        "?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes"
    )
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # Security & Auth
    SECRET_KEY: str = "development-secret-key-change-in-production-must-be-32-chars-min"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 30
    ARGON2_TIME_COST: int = 2
    ARGON2_MEMORY_COST: int = 65536
    ARGON2_PARALLELISM: int = 2

    # JWT hardening (see docs: SECURITY_CONFIGURATION_GUIDE.md)
    JWT_ISSUER: str = "mediate-mr-api"
    JWT_AUDIENCE: str = "mediate-mr-clients"
    # Accept access tokens issued before iss/aud/jti/sid were added. Turn OFF 15+ minutes after deploying.
    # Unset => True in development only; staging/production default to False.
    JWT_ACCEPT_LEGACY_TOKENS: bool = False

    # Brute-force protection
    LOGIN_MAX_FAILED_ATTEMPTS: int = 5
    LOGIN_LOCKOUT_MINUTES: int = 15

    # Sessions & devices (every user may hold ONE active session in total, phone or browser; not configurable)
    # A browser session ends after this many hours without use. Each token renewal starts the period again.
    # Phone sessions keep REFRESH_TOKEN_EXPIRE_DAYS.
    WEB_SESSION_IDLE_HOURS: int = Field(default=12, ge=1)
    DEVELOPER_OPTIONS_POLICY: Literal["BLOCK", "FLAG", "OFF"] = "BLOCK"  # blocks attendance/visit submissions
    ROOT_POLICY: Literal["BLOCK", "FLAG", "OFF"] = "FLAG"
    EMULATOR_POLICY: Literal["BLOCK", "FLAG", "OFF"] = "FLAG"
    # Debug (developer) builds of the app need Developer Options/USB debugging and often run on emulators.
    # When True, such builds are exempt from those device-posture blocks, but ONLY when ENVIRONMENT is not
    # "production": a production server never honours the exemption, so field users cannot bypass it.
    # Unset => True in development only; staging must opt in explicitly.
    ALLOW_DEBUG_BUILD_OVERRIDES: bool = False

    # Rate limiting (in-memory, per process; use a shared store when running several workers)
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_LOGIN_PER_MINUTE: int = 20  # per client IP
    RATE_LIMIT_REFRESH_PER_MINUTE: int = 60  # per client IP
    RATE_LIMIT_GENERAL_PER_MINUTE: int = 600  # per client IP

    # HTTP hardening
    MAX_REQUEST_BODY_BYTES: int = 1_048_576  # 1 MiB for JSON endpoints
    MAX_UPLOAD_BODY_BYTES: int = 12 * 1024 * 1024  # file and visit photo uploads: a 10 MB file plus the form around it
    TRUSTED_PROXY_IPS: list[str] = []  # only these peers may set X-Forwarded-For
    ALLOWED_HOSTS: list[str] = []  # empty = do not enforce the Host header
    EXPOSE_API_DOCS: bool | None = None  # None = on in development, off in production
    # Background jobs (attendance reminders). None = on in staging/production, off in development, so a local
    # server does not write reminders into a developer's database unless asked to.
    SCHEDULER_ENABLED: bool | None = None
    # Push delivery worker. Separate from SCHEDULER_ENABLED, and off everywhere unless switched on. It still sends
    # nothing while the system setting notifications.push_enabled is OFF.
    PUSH_WORKER_ENABLED: bool = False
    # Live notification updates over WebSocket. When off, the web and mobile apps fall back to polling.
    REALTIME_ENABLED: bool = True
    HSTS_ENABLED: bool | None = None  # None = on in production only

    # GPS risk engine (all thresholds documented in SECURITY_CONFIGURATION_GUIDE.md)
    GPS_ENFORCEMENT_MODE: Literal["OBSERVE", "ENFORCE"] = "OBSERVE"
    GPS_MAX_ACCURACY_M: float = 100.0  # reject above (ENFORCE)
    GPS_WARN_ACCURACY_M: float = 50.0  # flag above
    GPS_MAX_AGE_SECONDS: int = 120  # location older than this is stale
    GPS_MAX_FUTURE_SKEW_SECONDS: int = 60
    GPS_MAX_SPEED_KMH: float = 120.0
    GPS_JUMP_KM: float = 5.0
    GPS_JUMP_WINDOW_SECONDS: int = 60
    GPS_DUPLICATE_WINDOW_SECONDS: int = 300
    GPS_CLIENT_TIME_SKEW_SECONDS: int = 600
    SECURITY_NOTIFY_ADMINS: bool = True
    # Offline attendance: a punch queued on the phone without network is accepted up to this many hours later
    # (dated at server time minus the phone's monotonic wait). Older ones must be corrected by a Manager.
    OFFLINE_PUNCH_MAX_HOURS: int = 12

    # Storage
    STORAGE_PROVIDER: Literal["local", "s3", "azure"] = "local"
    LOCAL_STORAGE_PATH: str = "./storage"

    # Geofence Defaults
    DEFAULT_GEOFENCE_DOCTOR_RADIUS_METERS: float = 200.0
    DEFAULT_GEOFENCE_CHEMIST_RADIUS_METERS: float = 150.0
    MAX_LOCATION_ACCURACY_THRESHOLD_METERS: float = 100.0

    # Field Activity & Drill-Down Defaults
    VISITS_MORNING_CUTOFF_HOUR: int = 14
    VISITS_MISSING_DOCTOR_DAYS: int = 30
    VISITS_CALL_AVERAGE_DAYS: int = 30


    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        """Apply environment-dependent defaults and refuse to start staging/production with unsafe values."""
        fields_set = self.model_fields_set
        if self.ENVIRONMENT == "development":
            # Development keeps its convenient defaults unless the operator set them explicitly.
            if "DEBUG" not in fields_set:
                self.DEBUG = True
            if "JWT_ACCEPT_LEGACY_TOKENS" not in fields_set:
                self.JWT_ACCEPT_LEGACY_TOKENS = True
            if "ALLOW_DEBUG_BUILD_OVERRIDES" not in fields_set:
                self.ALLOW_DEBUG_BUILD_OVERRIDES = True
            return self

        problems: list[str] = []
        default_secret = type(self).model_fields["SECRET_KEY"].default
        if self.SECRET_KEY == default_secret or len(self.SECRET_KEY) < 32:
            problems.append("SECRET_KEY must be a unique random value of at least 32 characters")
        if self.DEBUG:
            problems.append("DEBUG must be False")
        if "*" in self.ALLOWED_ORIGINS:
            problems.append("ALLOWED_ORIGINS must list explicit origins (no '*')")
        if self.DATABASE_URL == type(self).model_fields["DATABASE_URL"].default or _SAMPLE_DB_PASSWORD in self.DATABASE_URL:
            problems.append("DATABASE_URL must be set to the real database (the built-in sample credentials are not allowed)")
        if not self.RATE_LIMIT_ENABLED:
            problems.append("RATE_LIMIT_ENABLED must be True")
        if self.ENVIRONMENT == "production":
            if not self.ALLOWED_HOSTS:
                problems.append("ALLOWED_HOSTS must list the public host names")
            if self.JWT_ACCEPT_LEGACY_TOKENS:
                problems.append("JWT_ACCEPT_LEGACY_TOKENS must be False")
            if self.EXPOSE_API_DOCS:
                problems.append("EXPOSE_API_DOCS must not be enabled")
        if problems:
            raise ValueError("Unsafe " + self.ENVIRONMENT + " configuration: " + "; ".join(problems))
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.EXPOSE_API_DOCS if self.EXPOSE_API_DOCS is not None else self.ENVIRONMENT != "production"

    @property
    def scheduler_enabled(self) -> bool:
        return self.SCHEDULER_ENABLED if self.SCHEDULER_ENABLED is not None else self.ENVIRONMENT != "development"

    @property
    def hsts_enabled(self) -> bool:
        return self.HSTS_ENABLED if self.HSTS_ENABLED is not None else self.ENVIRONMENT == "production"


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
