"""HTTP-level hardening: security headers, request body limits and rate limiting (pure ASGI middleware)."""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
# The only routes that may receive more than MAX_REQUEST_BODY_BYTES: up to MAX_UPLOAD_BODY_BYTES. Both check the file
# itself afterwards (type, and at most 10 MB). Everything else, the CSV import included, keeps the small limit.
_UPLOAD_PATH_RE = re.compile(r"/(?:files/upload|dcr/visits/\d+/photo)$")


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return value.decode("latin-1")
    return None


def client_ip_from_scope(scope: Scope) -> str:
    """Peer address, honouring X-Forwarded-For only when the peer is a configured trusted proxy."""
    client = scope.get("client")
    peer = client[0] if client else "unknown"
    if peer in get_settings().TRUSTED_PROXY_IPS:
        forwarded = _header(scope, b"x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()[:45] or peer
    return peer


async def _json_response(
    send: Send, status: int, body: dict[str, Any], extra_headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    payload = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]
    headers.extend(extra_headers or [])
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": payload})


class SlidingWindowLimiter:
    """In-memory per-process sliding-window counter (use a shared store when running several workers)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._last_gc = time.monotonic()

    def check(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Record a hit; return (allowed, retry_after_seconds)."""
        now = time.monotonic()
        hits = self._hits[key]
        cutoff = now - window_seconds
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            return False, max(1, int(hits[0] + window_seconds - now) + 1)
        hits.append(now)
        if now - self._last_gc > 300:  # drop idle keys occasionally
            self._last_gc = now
            for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - 3600]:
                self._hits.pop(k, None)
        return True, 0

    def reset(self) -> None:
        self._hits.clear()


limiter = SlidingWindowLimiter()


def _record_rate_limited(ip: str, path: str, request_id: str | None) -> None:
    """Persist a RATE_LIMITED security event (best effort; at most once per IP+path per minute)."""
    allowed, _ = limiter.check(f"evt:{ip}:{path}", 1, 60)
    if not allowed:
        return
    try:
        from app.db.session import SessionLocal
        from app.modules.security import events as sec_events
        from app.modules.security.events import SecurityEventService

        db = SessionLocal()
        try:
            SecurityEventService.record(
                db,
                sec_events.RATE_LIMITED,
                risk="MEDIUM",
                ip_address=ip,
                request_id=request_id,
                description="Request rate limit exceeded",
                metadata={"path": path},
                commit=True,
            )
        finally:
            db.close()
    except Exception:  # monitoring must never break request handling
        logger.warning("Could not record rate-limit security event", exc_info=True)


class RateLimitMiddleware:
    """Per-client-IP limits; stricter on /auth/login and /auth/refresh."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        settings = get_settings()
        if scope["type"] != "http" or not settings.RATE_LIMIT_ENABLED or scope["method"] == "OPTIONS":
            await self.app(scope, receive, send)
            return

        path: str = scope["path"]
        ip = client_ip_from_scope(scope)
        rules: list[tuple[str, int, int]] = [("all", settings.RATE_LIMIT_GENERAL_PER_MINUTE, 60)]
        if path.endswith("/auth/login"):
            rules.append(("login", settings.RATE_LIMIT_LOGIN_PER_MINUTE, 60))
        elif path.endswith("/auth/refresh"):
            rules.append(("refresh", settings.RATE_LIMIT_REFRESH_PER_MINUTE, 60))

        for name, limit, window in rules:
            ok, retry = limiter.check(f"{name}:{ip}", limit, window)
            if not ok:
                request_id = _header(scope, b"x-request-id")
                _record_rate_limited(ip, path, request_id if request_id and _REQUEST_ID_RE.match(request_id) else None)
                await _json_response(
                    send,
                    429,
                    {"detail": "Too many requests. Please slow down.", "code": "RATE_LIMITED", "errors": []},
                    [(b"retry-after", str(retry).encode())],
                )
                return
        await self.app(scope, receive, send)


class BodySizeLimitMiddleware:
    """Reject oversized request bodies (declared or streamed) before they reach the application."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS", "DELETE"):
            await self.app(scope, receive, send)
            return

        settings = get_settings()
        limit = (
            settings.MAX_UPLOAD_BODY_BYTES
            if _UPLOAD_PATH_RE.search(scope["path"])
            else settings.MAX_REQUEST_BODY_BYTES
        )
        declared = _header(scope, b"content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            await _json_response(
                send, 413, {"detail": "Request body too large", "code": "PAYLOAD_TOO_LARGE", "errors": []}
            )
            return

        received = 0
        too_large = False

        async def limited_receive() -> Message:
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        response_started = False

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if too_large and not response_started and message["type"] == "http.response.start":
                response_started = True
                await _json_response(
                    send, 413, {"detail": "Request body too large", "code": "PAYLOAD_TOO_LARGE", "errors": []}
                )
                return
            if too_large and response_started:
                return
            await send(message)

        await self.app(scope, limited_receive, guarded_send)


class SecurityHeadersMiddleware:
    """Adds defensive response headers to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        path: str = scope["path"]
        is_docs = (
            "/docs" in path
            or "/redoc" in path
            or "/scalar" in path
            or path.endswith("openapi.json")
        )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", [])]
                present = {k.lower() for k, _ in headers}

                def add(name: bytes, value: str) -> None:
                    if name not in present:
                        headers.append((name, value.encode()))

                add(b"x-content-type-options", "nosniff")
                add(b"x-frame-options", "DENY")
                add(b"referrer-policy", "no-referrer")
                add(b"permissions-policy", "geolocation=(), camera=(), microphone=()")
                if not is_docs:
                    add(b"content-security-policy", "default-src 'none'; frame-ancestors 'none'")
                # Every API response is per-user data: keep it out of browser and proxy caches.
                if not is_docs and "/api/" in path or "/auth/" in path:
                    add(b"cache-control", "no-store")
                    add(b"pragma", "no-cache")
                if settings.hsts_enabled:
                    add(b"strict-transport-security", "max-age=31536000; includeSubDomains")
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
