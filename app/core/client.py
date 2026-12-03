"""Client address resolution that only honours X-Forwarded-For from configured proxies."""

from __future__ import annotations

from fastapi import Request

from app.core.config import get_settings


def get_client_ip(request: Request) -> str | None:
    """Real client IP: the socket peer, unless the peer is a trusted proxy that supplied X-Forwarded-For."""
    peer = request.client.host if request.client else None
    trusted = get_settings().TRUSTED_PROXY_IPS
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and peer and peer in trusted:
        return forwarded.split(",")[0].strip()[:45] or peer
    return peer
