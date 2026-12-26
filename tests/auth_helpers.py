"""Sign test accounts in the way the real clients do.

There is one sign-in method for every role: Registration Code + registered mobile (``POST /auth/login``).
``sign_in`` keeps the old ``(client, email, password)`` call shape so existing tests stay readable: the
password is ignored, the account's code/mobile are looked up (and, for fixtures created without them, given
unique test-only values). Every sign-in carries a device id: a phone for MRs, a browser for the other roles.

Because only one session per user is allowed, ``sign_in`` first revokes the user's earlier sessions
(``fresh=True``, the default) so fixtures and repeated sign-ins in one test do not trip the single-device
rule. Pass ``fresh=False`` to exercise that rule itself.
"""

from __future__ import annotations

import hashlib
import itertools
import uuid
from typing import Any

from fastapi.testclient import TestClient

from app.common.validators import mobile_match_key
from app.modules.auth.models import RefreshToken
from app.modules.users.models import EmployeeProfile, User

# 70000xxxxx: a test-only range far from seeded (98...) and real numbers
_test_mobiles = itertools.count(7000000001)
_test_codes = itertools.count(1001)


def next_test_mobile() -> str:
    return str(next(_test_mobiles))


def _session():  # imported lazily: conftest sets DATABASE_URL before app modules load
    from tests.conftest import TestingSessionLocal

    return TestingSessionLocal()


def device_for(email: str) -> dict[str, str]:
    """Stable fake device identity for an account (as one phone would send it)."""
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:16]
    return {"device_id": f"test-device-{digest}", "platform": "android", "model": "Pixel Test"}


def new_device(label: str = "x") -> dict[str, str]:
    return {"device_id": f"test-device-{label}-{uuid.uuid4().hex[:8]}", "platform": "android", "model": "Pixel Test"}


def browser_for(email: str) -> dict[str, str]:
    """Stable fake browser identity for an account (as the web portal would send it)."""
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]
    return {"device_id": f"web-{digest}", "platform": "web", "model": "Chrome on Windows"}


def new_browser() -> dict[str, str]:
    return {"device_id": f"web-{uuid.uuid4().hex}", "platform": "web", "model": "Chrome on Windows"}


def login_credentials(email: str) -> tuple[str, str, str] | None:
    """(reg_code, 10-digit mobile, role code) of this account; None when no such account exists.

    Accounts created by fixtures without a code or mobile are given unique test-only values.
    """
    db = _session()
    try:
        user = db.query(User).filter(User.email == email.strip().lower()).first()
        if not user or not user.role:
            return None
        profile = user.employee_profile
        if profile is None:
            profile = EmployeeProfile(user_id=user.id)
            db.add(profile)
        if not profile.reg_code:
            profile.reg_code = f"MED{next(_test_codes)}"
        if not mobile_match_key(user.phone):
            user.phone = next_test_mobile()
        db.commit()
        return profile.reg_code, mobile_match_key(user.phone) or "", user.role.code
    finally:
        db.close()


def revoke_sessions(email: str) -> None:
    db = _session()
    try:
        user = db.query(User).filter(User.email == email.strip().lower()).first()
        if user:
            db.query(RefreshToken).filter(
                RefreshToken.user_id == user.id, RefreshToken.is_revoked.is_(False)
            ).update({"is_revoked": True})
            db.commit()
    finally:
        db.close()


def sign_in(
    client: TestClient,
    email: str,
    password: str | None = None,
    device: dict[str, Any] | None = None,
    fresh: bool = True,
    **kwargs: Any,
):
    """POST /auth/login for this account and return the raw response (``password`` is ignored)."""
    creds = login_credentials(email)
    if creds is None:  # unknown account: still send a well-formed request so the server answers 401
        body: dict[str, Any] = {"reg_code": "MED99999", "mobile": "7999999999"}
    else:
        reg_code, mobile, role = creds
        body = {"reg_code": reg_code, "mobile": mobile}
        if fresh:
            revoke_sessions(email)
        if device is None:
            device = device_for(email) if role == "MR" else browser_for(email)
    if device:
        body["device"] = device
    return client.post("/api/v1/auth/login", json=body, **kwargs)


def create_account(
    client: TestClient,
    admin_headers: dict[str, str],
    email: str,
    role_code: str = "MR",
    full_name: str = "Test Account",
    **extra: Any,
):
    """Create a user through the real admin endpoint (code and mobile are assigned as in production)."""
    payload: dict[str, Any] = {
        "email": email,
        "full_name": full_name,
        "role_code": role_code,
        "phone": next_test_mobile(),
        **extra,
    }
    return client.post("/api/v1/users", json=payload, headers=admin_headers)
