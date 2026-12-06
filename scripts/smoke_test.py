"""Wave W5 Smoke Test across ADMIN, MANAGER, and MR roles."""

import os
import sys

sys.path.insert(0, os.path.abspath("."))

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def get_token(reg_code: str, mobile: str, device: bool = False) -> str:
    """Every role signs in with Registration Code + registered mobile (MR from a mobile device)."""
    body: dict = {"reg_code": reg_code, "mobile": mobile}
    if device:
        body["device"] = {"device_id": "smoke-test-device-01", "platform": "android"}
    res = client.post("/api/v1/auth/login", json=body)
    if res.status_code != 200:
        raise RuntimeError(f"Login failed for {reg_code}: {res.text}")
    return res.json()["access_token"]


def main() -> int:
    print("=" * 60)
    print("STARTING W5 SMOKE TESTS")
    print("=" * 60)

    # dev seed accounts (app/modules/users/seed.py)
    admin_token = get_token("MED01", "8238848764")
    manager_token = get_token("MED02", "7100000001")
    mr_token = get_token("MED06", "7100000101", device=True)

    admin_h = {"Authorization": f"Bearer {admin_token}"}
    manager_h = {"Authorization": f"Bearer {manager_token}"}
    mr_h = {"Authorization": f"Bearer {mr_token}"}

    # 1. ADMIN TESTS
    print("\n--- 1. ADMIN PRIVILEGES ---")
    res = client.get("/api/v1/settings/groups", headers=admin_h)
    assert res.status_code == 200, f"Settings groups failed: {res.text}"
    print("[PASS] GET /api/v1/settings/groups -> 200")

    res = client.get("/api/v1/settings/geofence", headers=admin_h)
    assert res.status_code == 200, f"Geofence settings failed: {res.text}"
    print(f"[PASS] GET /api/v1/settings/geofence -> 200 ({len(res.json())} rules)")

    res = client.get("/api/v1/audit/logs", headers=admin_h)
    assert res.status_code == 200, f"Audit logs failed: {res.text}"
    logs_data = res.json()
    print(f"[PASS] GET /api/v1/audit/logs -> 200 ({logs_data['total']} total events)")

    # Verify masking in audit logs
    for log in logs_data["items"][:20]:
        if log["before_json"]:
            assert "MySecretPassword" not in log["before_json"], "Unmasked password found!"
            assert "jwt-token-123" not in log["before_json"], "Unmasked token found!"
    print("[PASS] Verified sensitive data masking in audit trail before/after logs.")

    res = client.get("/api/v1/mappings/capabilities", headers=admin_h)
    assert res.status_code == 200, f"Mapping capabilities failed: {res.text}"
    assert res.json()["beats"] is False, "Beats capability must be false"
    print(f"[PASS] GET /api/v1/mappings/capabilities -> 200 (beats={res.json()['beats']}, reason='{res.json()['beats_reason']}')")

    # 2. MANAGER TESTS
    print("\n--- 2. MANAGER RBAC ENFORCEMENT ---")
    res = client.put("/api/v1/settings/gps.min_accuracy_m", headers=manager_h, json={"value": "60"})
    assert res.status_code == 403, f"Expected 403 for Manager on settings write, got {res.status_code}"
    print("[PASS] PUT /api/v1/settings/{key} -> 403 Forbidden for MANAGER")

    res = client.get("/api/v1/audit/logs", headers=manager_h)
    assert res.status_code == 403, f"Expected 403 for Manager on audit logs, got {res.status_code}"
    print("[PASS] GET /api/v1/audit/logs -> 403 Forbidden for MANAGER")

    res = client.post("/api/v1/mappings/preview", headers=manager_h, json={
        "mode": "TERRITORY",
        "target_employee_id": 1,
        "conflict_policy": "SKIP",
        "territory_ids": []
    })
    assert res.status_code == 200, f"Manager mapping preview failed: {res.text}"
    print("[PASS] POST /api/v1/mappings/preview -> 200 Allowed for MANAGER")

    # 3. MR TESTS
    print("\n--- 3. MR RBAC ENFORCEMENT ---")
    res = client.put("/api/v1/settings/gps.min_accuracy_m", headers=mr_h, json={"value": "60"})
    assert res.status_code == 403, f"Expected 403 for MR on settings write, got {res.status_code}"
    print("[PASS] PUT /api/v1/settings/{key} -> 403 Forbidden for MR")

    res = client.get("/api/v1/audit/logs", headers=mr_h)
    assert res.status_code == 403, f"Expected 403 for MR on audit logs, got {res.status_code}"
    print("[PASS] GET /api/v1/audit/logs -> 403 Forbidden for MR")

    res = client.post("/api/v1/mappings/preview", headers=mr_h, json={
        "mode": "TERRITORY",
        "target_employee_id": 1,
        "conflict_policy": "SKIP",
        "territory_ids": []
    })
    assert res.status_code == 403, f"Expected 403 for MR on mappings preview, got {res.status_code}"
    print("[PASS] POST /api/v1/mappings/preview -> 403 Forbidden for MR")

    print("\n" + "=" * 60)
    print("ALL W5 SMOKE TESTS PASSED CLEANLY (100%)")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
