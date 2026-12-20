"""Tests for Attendance, Pre-call Planning, DCR Visits, and Follow-ups."""

from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from tests.auth_helpers import sign_in


def get_token(client: TestClient, role: str = "mr") -> str:
    """Helper to authenticate and get JWT access token."""
    creds = {
        "admin": ("admin@mediatehealthcare.com", "Admin@123"),
        "mr": ("mr@mediatehealthcare.com", "Mr@123"),
        "manager": ("manager@mediatehealthcare.com", "Manager@123"),
    }
    email, password = creds.get(role, ("mr@mediatehealthcare.com", "Mr@123"))
    response = sign_in(client, email, password)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def test_attendance_lifecycle(client: TestClient) -> None:
    """Verify check-in, duplicate prevention, and check-out."""
    token = get_token(client, "mr")

    # 1. Morning Check-in
    check_in_resp = client.post(
        "/api/v1/attendance/check-in",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "latitude": 19.0760,
            "longitude": 72.8777,
            "accuracy": 10.5,
            "address": "Bandra Kurla Complex, Mumbai",
            "remarks": "Started day at BKC",
            "client_uuid": "att-checkin-uuid-001",
        },
    )
    assert check_in_resp.status_code == 201, check_in_resp.text
    data = check_in_resp.json()
    assert data["status"] == "PRESENT"
    assert data["check_in_time"] is not None

    # 2. Duplicate check-in on same day should return 409
    dup_resp = client.post(
        "/api/v1/attendance/check-in",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "latitude": 19.0760,
            "longitude": 72.8777,
            "client_uuid": "att-checkin-uuid-002",
        },
    )
    assert dup_resp.status_code == 409

    # 3. Idempotent check-in with same client_uuid should return 200/201 without error
    idem_resp = client.post(
        "/api/v1/attendance/check-in",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "latitude": 19.0760,
            "longitude": 72.8777,
            "client_uuid": "att-checkin-uuid-001",
        },
    )
    assert idem_resp.status_code in [200, 201]

    # 4. Check Today status
    today_resp = client.get(
        "/api/v1/attendance/today",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert today_resp.status_code == 200
    assert today_resp.json()["id"] == data["id"]

    # 5. Evening Check-out
    check_out_resp = client.post(
        "/api/v1/attendance/check-out",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "latitude": 19.0765,
            "longitude": 72.8780,
            "remarks": "Completed daily calls",
        },
    )
    assert check_out_resp.status_code == 200, check_out_resp.text
    out_data = check_out_resp.json()
    assert out_data["check_out_time"] is not None


def test_dcr_visit_flow_with_geofence_and_followup(client: TestClient) -> None:
    """Verify DCR submission with doctor GPS, server geofence, and post-call analysis."""
    mr_token = get_token(client, "mr")

    # 1. Create a Doctor with known coordinates
    doc_resp = client.post(
        "/api/v1/customers/doctors",
        headers={"Authorization": f"Bearer {mr_token}"},
        json={
            "full_name": "Dr. DCR Test Cardiologist",
            "specialization": "Cardiology",
            "category": "A",
            "phone": "9811122233",
            "latitude": 19.0520,
            "longitude": 72.8291,
        },
    )
    assert doc_resp.status_code == 201, doc_resp.text
    doctor_id = doc_resp.json()["id"]

    # 2. Create Pre-call Plan for today
    today_str = date.today().isoformat()
    plan_resp = client.post(
        "/api/v1/dcr/plans",
        headers={"Authorization": f"Bearer {mr_token}"},
        json={
            "plan_date": today_str,
            "customer_type": "DOCTOR",
            "doctor_id": doctor_id,
            "priority": "HIGH",
            "visit_purpose": "Discuss new cardiology line",
            "client_uuid": "plan-uuid-001",
        },
    )
    assert plan_resp.status_code == 201, plan_resp.text
    plan_id = plan_resp.json()["id"]

    # 3. Submit DCR Visit (Located right next to doctor: 19.05205, 72.82912)
    next_week = (date.today() + timedelta(days=7)).isoformat()
    dcr_payload = {
        "dcr_date": today_str,
        "customer_type": "DOCTOR",
        "doctor_id": doctor_id,
        "planned_visit_id": plan_id,
        "visit_type": "INDEPENDENT",
        "call_time": datetime.utcnow().isoformat(),
        "call_duration_minutes": 20,
        "latitude": 19.05205,
        "longitude": 72.82912,
        "remarks": "Doctor interested in cardio formulation",
        "client_uuid": "dcr-uuid-001",
        "post_call_analysis": {
            "call_outcome": "HIGHLY_INTERESTED",
            "doctor_feedback": "Requested the clinical brochure",
            "prescription_commitment": "HIGH",
            "next_visit_date": next_week,
            "follow_up_required": True,
            "follow_up_notes": "Deliver cardiology brochure",
        },
    }

    dcr_resp = client.post(
        "/api/v1/dcr/visits",
        headers={"Authorization": f"Bearer {mr_token}"},
        json=dcr_payload,
    )
    assert dcr_resp.status_code == 201, dcr_resp.text
    dcr_data = dcr_resp.json()

    # Verify Server Geofence
    assert dcr_data["is_geofence_verified"] is True
    assert dcr_data["distance_to_customer_meters"] is not None
    assert dcr_data["distance_to_customer_meters"] < 50.0
    assert "pob_amount" not in dcr_data

    # Verify Post-call analysis and products
    assert dcr_data["post_call_analysis"] is not None
    assert dcr_data["post_call_analysis"]["call_outcome"] == "HIGHLY_INTERESTED"
    assert "product_details" not in dcr_data

    # 4. Verify Linked Planned Visit was marked as COMPLETED
    plans_list = client.get(
        f"/api/v1/dcr/plans?plan_date={today_str}",
        headers={"Authorization": f"Bearer {mr_token}"},
    ).json()
    completed_plan = next((p for p in plans_list if p["id"] == plan_id), None)
    assert completed_plan is not None
    assert completed_plan["status"] == "COMPLETED"

    # 5. Verify Auto-created Follow-up (Feature 23)
    fu_resp = client.get(
        "/api/v1/dcr/follow-ups",
        headers={"Authorization": f"Bearer {mr_token}"},
    )
    assert fu_resp.status_code == 200
    fu_list = fu_resp.json()
    assert len(fu_list) > 0
    created_fu = fu_list[0]
    assert created_fu["doctor_id"] == doctor_id
    assert created_fu["status"] == "PENDING"

    # 6. Complete the follow-up
    comp_resp = client.post(
        f"/api/v1/dcr/follow-ups/{created_fu['id']}/complete",
        headers={"Authorization": f"Bearer {mr_token}"},
    )
    assert comp_resp.status_code == 200
    assert comp_resp.json()["status"] == "COMPLETED"

    # 7. Check Daily Summary
    summary_resp = client.get(
        f"/api/v1/dcr/summary?dcr_date={today_str}",
        headers={"Authorization": f"Bearer {mr_token}"},
    )
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["total_calls"] >= 1
    assert summary["doctor_calls"] >= 1
    assert summary["geofence_verified_count"] >= 1
    assert "total_pob_amount" not in summary


def test_visit_to_other_doctor_does_not_complete_plan(client: TestClient) -> None:
    """A visit carrying a plan id but for a different doctor must not close that plan."""
    headers = {"Authorization": f"Bearer {get_token(client, 'mr')}"}
    today_str = date.today().isoformat()

    doctor_ids = []
    for name in ("Dr. Planned Bug8", "Dr. Visited Bug8"):
        resp = client.post(
            "/api/v1/customers/doctors",
            headers=headers,
            json={"full_name": name, "specialization": "Cardiology", "category": "A"},
        )
        assert resp.status_code == 201, resp.text
        doctor_ids.append(resp.json()["id"])
    planned_doc, other_doc = doctor_ids

    plan_resp = client.post(
        "/api/v1/dcr/plans",
        headers=headers,
        json={
            "plan_date": today_str,
            "customer_type": "DOCTOR",
            "doctor_id": planned_doc,
            "client_uuid": "plan-bug8-001",
        },
    )
    assert plan_resp.status_code == 201, plan_resp.text
    plan_id = plan_resp.json()["id"]

    def visit(doctor_id: int, uuid: str) -> dict:
        resp = client.post(
            "/api/v1/dcr/visits",
            headers=headers,
            json={
                "dcr_date": today_str,
                "customer_type": "DOCTOR",
                "doctor_id": doctor_id,
                "planned_visit_id": plan_id,
                "visit_type": "INDEPENDENT",
                "client_uuid": uuid,
            },
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    def plan_status() -> str:
        plans = client.get(f"/api/v1/dcr/plans?plan_date={today_str}", headers=headers).json()
        return next(p for p in plans if p["id"] == plan_id)["status"]

    # Wrong doctor: plan stays open and the visit is not linked to it.
    wrong = visit(other_doc, "dcr-bug8-wrong")
    assert wrong.get("planned_visit_id") is None
    assert plan_status() == "PLANNED"

    # Right doctor: plan is completed and linked.
    right = visit(planned_doc, "dcr-bug8-right")
    assert right.get("planned_visit_id") == plan_id
    assert plan_status() == "COMPLETED"


def test_multiple_dcr_visits_without_client_uuid_no_duplicate_error(client: TestClient) -> None:
    """Verify multiple DCR visits with client_uuid=None can be created without duplicate key error."""
    mr_token = get_token(client, "mr")
    today_str = date.today().isoformat()

    # Create a chemist
    chem_resp = client.post(
        "/api/v1/customers/chemists",
        headers={"Authorization": f"Bearer {mr_token}"},
        json={
            "shop_name": "Unique Test Chemist Store",
            "phone": "9822334455",
            "latitude": 19.0760,
            "longitude": 72.8777,
        },
    )
    assert chem_resp.status_code == 201, chem_resp.text
    chemist_id = chem_resp.json()["id"]

    # Submit 1st visit with client_uuid=None
    resp1 = client.post(
        "/api/v1/dcr/visits",
        headers={"Authorization": f"Bearer {mr_token}"},
        json={
            "dcr_date": today_str,
            "customer_type": "CHEMIST",
            "chemist_id": chemist_id,
            "visit_type": "INDEPENDENT",
            "remarks": "First visit without uuid",
            "client_uuid": None,
        },
    )
    assert resp1.status_code == 201, resp1.text

    # Submit 2nd visit with client_uuid=None (used to fail with SQL Server duplicate key error)
    resp2 = client.post(
        "/api/v1/dcr/visits",
        headers={"Authorization": f"Bearer {mr_token}"},
        json={
            "dcr_date": today_str,
            "customer_type": "CHEMIST",
            "chemist_id": chemist_id,
            "visit_type": "INDEPENDENT",
            "remarks": "Second visit without uuid",
            "client_uuid": None,
        },
    )
    assert resp2.status_code == 201, resp2.text
    assert resp1.json()["id"] != resp2.json()["id"]
    assert resp1.json()["client_uuid"] is not None
    assert resp2.json()["client_uuid"] is not None
    assert resp1.json()["client_uuid"] != resp2.json()["client_uuid"]

