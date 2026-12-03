"""Request ID tracking middleware."""

import re
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Middleware that assigns a unique X-Request-ID header to every incoming request.

    A client-supplied id is only honoured when it is a short safe token, so it can never inject
    log lines or oversized values into logs and audit records.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = request.headers.get("X-Request-ID")
        if not request_id or not _SAFE_ID.match(request_id):
            request_id = str(uuid.uuid4())

        # Store in request state for access in logs/handlers
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
