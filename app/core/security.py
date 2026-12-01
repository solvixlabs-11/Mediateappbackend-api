"""Cryptographic, password hashing, and JWT token utilities."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import get_settings

settings = get_settings()

pwd_context = CryptContext(
    schemes=["argon2"],
    deprecated="auto",
    argon2__time_cost=settings.ARGON2_TIME_COST,
    argon2__memory_cost=settings.ARGON2_MEMORY_COST,
    argon2__parallelism=settings.ARGON2_PARALLELISM,
)


def hash_password(password: str) -> str:
    """Hash plain password using Argon2."""
    return str(pwd_context.hash(password))


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify plain password against hashed password."""
    return bool(pwd_context.verify(plain_password, hashed_password))


def hash_token(token: str) -> str:
    """Compute SHA-256 hash of a raw token string for secure database storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(
    subject: str | int,
    role: str,
    permissions: list[str] | None = None,
    expires_delta: timedelta | None = None,
    session_id: str | None = None,
    device_id: str | None = None,
) -> tuple[str, datetime]:
    """Generate a signed JWT access token bound to a session (``sid``) and optional device (``did``)."""
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode: dict[str, Any] = {
        "sub": str(subject),
        "role": role,
        "permissions": permissions or [],
        "type": "access",
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    if session_id:
        to_encode["sid"] = session_id
    if device_id:
        to_encode["did"] = device_id

    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt, expire


def create_refresh_token(
    family_id: str | None = None,
    expires_delta: timedelta | None = None,
) -> tuple[str, str, str, datetime]:
    """Generate a raw refresh token, its sha256 hash, family id, and expiration."""
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    raw_token = secrets.token_urlsafe(48)
    token_hash = hash_token(raw_token)
    fam_id = family_id or str(uuid.uuid4())

    return raw_token, token_hash, fam_id, expire


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed JWT access token."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        # Pin the algorithm list (never trust the token header) and validate issuer/audience.
        # Tokens minted before iss/aud existed are accepted only while JWT_ACCEPT_LEGACY_TOKENS is on.
        unverified = jwt.get_unverified_claims(token)
        is_legacy = "iss" not in unverified and "aud" not in unverified
        if is_legacy and not settings.JWT_ACCEPT_LEGACY_TOKENS:
            raise JWTError("legacy token no longer accepted")
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            audience=None if is_legacy else settings.JWT_AUDIENCE,
            issuer=None if is_legacy else settings.JWT_ISSUER,
            options={"verify_aud": not is_legacy, "verify_iss": not is_legacy},
        )
        token_type = payload.get("type")
        if token_type != "access":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token type",
                headers={"WWW-Authenticate": "Bearer"},
            )
        subject = payload.get("sub")
        if subject is None:
            raise credentials_exception
        return dict(payload)
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
