"""Test suite for Wave W7 backend features.

Features tested:
1. Delete My Visits: preview token, atomic soft-delete, follow-up side effects, restore window.
2. Tour Plan Lock: cutoff enforcement, scope checks, admin override, lock & unlock lifecycle.
"""

from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrVisit, FollowUp
from app.modules.users.models import User
from tests.auth_helpers import sign_in


def get_token(client: TestClient, email: str = "admin@mediatehealthcare.com", password: str = "Admin@123") -> str:
    """Helper to authenticate and return access token."""
    res = sign_in(client, email, password)
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def test_delete_my_visits_with_side_effects_and_restore(client: TestClient, db_session: Session) -> None:
    """Test preview token, soft-delete with follow-up cancellation, and restore."""
    admin_token = get_token(client)
    headers = {"Authorization": f"Bearer {admin_token}"}

    user = db_session.query(User).filter(User.email == "admin@mediatehealthcare.com").first()

    # Create a DcrVisit and its FollowUp
    visit = DcrVisit(
        user_id=user.id,
        dcr_date=date(2026, 11, 20),
        customer_type="DOCTOR",
        status="SUBMITTED",
    )
    db_session.add(visit)
    db_session.flush()

    follow_up = FollowUp(
        user_id=user.id,
        customer_type="DOCTOR",
        dcr_visit_id=visit.id,
        due_date=date(2026, 11, 25),
        title="Collect order payment",
        status="PENDING",
    )
    # Bug 9: finished work and the MR's own cancellations must survive a delete + restore unchanged
    done = FollowUp(user_id=user.id, customer_type="DOCTOR", dcr_visit_id=visit.id, due_date=date(2026, 11, 22),
                    title="Brochure delivered", status="COMPLETED")
    dropped = FollowUp(user_id=user.id, customer_type="DOCTOR", dcr_visit_id=visit.id, due_date=date(2026, 11, 23),
                       title="Not needed any more", status="CANCELLED")
    db_session.add_all([follow_up, done, dropped])
    db_session.commit()

    # 1. Preview deletion
    prev_res = client.post(
        "/api/v1/admin/visits/delete-preview",
        json={"employee_ids": [user.id], "start_date": "2026-11-19", "end_date": "2026-11-21"},
        headers=headers,
    )
    assert prev_res.status_code == 200
    prev_data = prev_res.json()
    assert prev_data["total_matching_visits"] >= 1
    token = prev_data["preview_token"]
    assert token.startswith("PV-")

    # 2. Execute deletion
    del_res = client.post(
        "/api/v1/admin/visits/delete",
        json={"preview_token": token, "reason": "Test accidental double entry clean-up"},
        headers=headers,
    )
    assert del_res.status_code == 200
    del_data = del_res.json()
    assert del_data["deleted_count"] >= 1
    assert "planned_visits_reverted" not in del_data
    assert del_data["follow_ups_cancelled"] == 1  # only the PENDING one
    batch = del_data["deletion_token"]
    assert batch.startswith("DEL-")

    # Verify database state after soft delete
    for row in (visit, follow_up, done, dropped):
        db_session.refresh(row)
    assert visit.deleted_at is not None
    assert visit.deletion_token == batch
    assert follow_up.status == "CANCELLED"  # Cancelled by the delete
    assert done.status == "COMPLETED"  # finished work is not touched

    # 3. Token reuse should fail
    repeat_res = client.post(
        "/api/v1/admin/visits/delete",
        json={"preview_token": token, "reason": "Repeat delete"},
        headers=headers,
    )
    assert repeat_res.status_code == 400

    # 4. Restore visits
    restore_res = client.post(
        "/api/v1/admin/visits/restore",
        json={"deletion_token": batch, "reason": "Accidental deletion restored"},
        headers=headers,
    )
    assert restore_res.status_code == 200
    rest_data = restore_res.json()
    assert rest_data["restored_count"] == 1
    assert rest_data["follow_ups_restored"] == 1

    for row in (visit, follow_up, done, dropped):
        db_session.refresh(row)
    assert visit.deleted_at is None
    assert "planned_visits_restored" not in rest_data
    assert follow_up.status == "PENDING"  # re-opened: this delete had cancelled it
    assert done.status == "COMPLETED"
    assert dropped.status == "CANCELLED"  # the MR's own cancellation is kept


def test_delete_refuses_when_the_previewed_set_changed(client: TestClient, db_session: Session) -> None:
    """Bug 9c: confirm never deletes a visit the admin did not see in the preview (and the token is not memory-bound)."""
    headers = {"Authorization": f"Bearer {get_token(client)}"}
    user = db_session.query(User).filter(User.email == "admin@mediatehealthcare.com").first()
    db_session.add(DcrVisit(user_id=user.id, dcr_date=date(2026, 10, 5), customer_type="DOCTOR", status="SUBMITTED"))
    db_session.commit()
    flt = {"employee_ids": [user.id], "start_date": "2026-10-01", "end_date": "2026-10-31"}
    prev = client.post("/api/v1/admin/visits/delete-preview", json=flt, headers=headers).json()
    assert prev["total_matching_visits"] == 1

    # A visit recorded after the preview is never included: the preview's set is fixed by the token
    late = DcrVisit(user_id=user.id, dcr_date=date(2026, 10, 6), customer_type="DOCTOR", status="SUBMITTED")
    db_session.add(late)
    db_session.commit()
    res = client.post("/api/v1/admin/visits/delete",
                      json={"preview_token": prev["preview_token"], "reason": "Cleaning October"}, headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["deleted_count"] == 1
    db_session.refresh(late)
    assert late.deleted_at is None

    # A set that shrank since the preview is refused (409), and a tampered token is rejected (400)
    db_session.add(DcrVisit(user_id=user.id, dcr_date=date(2026, 9, 5), customer_type="DOCTOR", status="SUBMITTED"))
    db_session.add(DcrVisit(user_id=user.id, dcr_date=date(2026, 9, 6), customer_type="DOCTOR", status="SUBMITTED"))
    db_session.commit()
    flt = {"employee_ids": [user.id], "start_date": "2026-09-01", "end_date": "2026-09-30"}
    prev = client.post("/api/v1/admin/visits/delete-preview", json=flt, headers=headers).json()
    one = db_session.query(DcrVisit).filter(DcrVisit.dcr_date == date(2026, 9, 5)).first()
    one.deleted_at = datetime.now(UTC)
    db_session.commit()
    res = client.post("/api/v1/admin/visits/delete",
                      json={"preview_token": prev["preview_token"], "reason": "Cleaning September"}, headers=headers)
    assert res.status_code == 409, res.text
    bad = prev["preview_token"][:-2] + ("00" if not prev["preview_token"].endswith("00") else "11")
    res = client.post("/api/v1/admin/visits/delete",
                      json={"preview_token": bad, "reason": "Cleaning September"}, headers=headers)
    assert res.status_code == 400


def test_restore_reports_only_what_it_restored(client: TestClient, db_session: Session) -> None:
    """Bug 9b: visits past the 30-day window are skipped and the reply says so."""
    headers = {"Authorization": f"Bearer {get_token(client)}"}
    user = db_session.query(User).filter(User.email == "admin@mediatehealthcare.com").first()
    now = datetime.now(UTC)
    fresh = DcrVisit(user_id=user.id, dcr_date=date(2026, 8, 1), customer_type="DOCTOR", status="SUBMITTED",
                     deleted_at=now - timedelta(days=2), deletion_token="DEL-TESTBATCH")
    old = DcrVisit(user_id=user.id, dcr_date=date(2026, 8, 2), customer_type="DOCTOR", status="SUBMITTED",
                   deleted_at=now - timedelta(days=45), deletion_token="DEL-TESTBATCH")
    db_session.add_all([fresh, old])
    db_session.commit()
    res = client.post("/api/v1/admin/visits/restore", json={"deletion_token": "DEL-TESTBATCH"}, headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["restored_count"], body["skipped_expired"]) == (1, 1)
    assert "1 visit(s) were not restored" in body["message"]
    # Only expired visits left: nothing can be restored, and the reply says why
    res = client.post("/api/v1/admin/visits/restore", json={"deletion_token": "DEL-TESTBATCH"}, headers=headers)
    assert res.status_code == 409


def test_tour_plan_lock_enforcement_and_admin_override(client: TestClient, db_session: Session) -> None:
    """Test cutoff lock enforcement on tour creation and admin override."""
    admin_token = get_token(client)
    headers = {"Authorization": f"Bearer {admin_token}"}

    # Lock month 8 (August 2027)
    lock_res = client.post(
        "/api/v1/tour-plan-locks",
        json={
            "scope": "ALL",
            "month": 8,
            "year": 2027,
            "financial_year": "2027-2028",
            "cutoff_date": "2027-07-25",
            "reason": "August cycle tour deadline lock",
        },
        headers=headers,
    )
    assert lock_res.status_code == 201
    lock_id = lock_res.json()["id"]

    # 1. Attempt to create tour without override in locked month -> 400 TOUR_PLAN_LOCKED
    tour_payload = {
        "title": "August Field Tour",
        "start_date": "2027-08-01",
        "end_date": "2027-08-05",
        "route_details": "Mumbai - Pune Highway",
        "objectives": "Product sampling & doctor meetings",
    }
    fail_res = client.post("/api/v1/tours", json=tour_payload, headers=headers)
    assert fail_res.status_code == 400
    assert "TOUR_PLAN_LOCKED" in fail_res.json()["detail"]

    # 2. Admin override with valid reason -> 201 Created
    override_payload = {
        **tour_payload,
        "admin_override_reason": "Emergency territory re-alignment authorized by VP Sales",
    }
    ok_res = client.post("/api/v1/tours", json=override_payload, headers=headers)
    assert ok_res.status_code == 201
    assert ok_res.json()["title"] == "August Field Tour"

    # 3. Unlock lock
    unlock_res = client.post(
        f"/api/v1/tour-plan-locks/{lock_id}/unlock",
        json={"reason": "Unlocked for extended cycle planning"},
        headers=headers,
    )
    assert unlock_res.status_code == 200
    assert unlock_res.json()["status"] == "UNLOCKED"
