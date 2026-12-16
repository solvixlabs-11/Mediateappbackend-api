"""Comprehensive tests for Call Averages (Target=8), POB Removal, and Individual MR Activity Report."""

from __future__ import annotations

import io
from datetime import date, datetime

import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password
from app.modules.attendance.models import Attendance
from app.modules.customers.models import Chemist, Doctor, Stockist
from app.modules.dcr.models import DcrVisit
from app.modules.territories.models import Territory, UserTerritoryAssignment
from app.modules.users.models import ManagerMRAssignment, Role, User


def _token_for(user: User, role_code: str) -> str:
    perms = ["*"] if role_code == "ADMIN" else ["dashboard:read", "reports:read", "reports:export"]
    tok, _ = create_access_token(user.id, role=role_code, permissions=perms)
    return tok


def test_call_averages_and_individual_mr_activity_report(
    client: TestClient, db_session: Session
) -> None:
    """Verify Doctor/Chemist/Stockist Call Averages (target=8), data completeness, scoping, and exports."""
    admin_role = db_session.query(Role).filter(Role.code == "ADMIN").first()
    mgr_role = db_session.query(Role).filter(Role.code == "MANAGER").first()
    mr_role = db_session.query(Role).filter(Role.code == "MR").first()
    assert admin_role and mgr_role and mr_role

    admin_user = db_session.query(User).filter(User.role_id == admin_role.id).first()
    assert admin_user is not None

    # Create isolated Managers and MRs to test strict scoping
    mgr_a = User(
        full_name="Manager Alpha",
        email="mgr.alpha@test.local",
        hashed_password=hash_password("Pass@123"),
        role_id=mgr_role.id,
        is_active=True,
    )
    mgr_b = User(
        full_name="Manager Beta",
        email="mgr.beta@test.local",
        hashed_password=hash_password("Pass@123"),
        role_id=mgr_role.id,
        is_active=True,
    )
    mr_a = User(
        full_name="MR Alpha",
        email="mr.alpha@test.local",
        hashed_password=hash_password("Pass@123"),
        role_id=mr_role.id,
        is_active=True,
    )
    mr_b = User(
        full_name="MR Beta",
        email="mr.beta@test.local",
        hashed_password=hash_password("Pass@123"),
        role_id=mr_role.id,
        is_active=True,
    )
    db_session.add_all([mgr_a, mgr_b, mr_a, mr_b])
    db_session.flush()

    db_session.add_all(
        [
            ManagerMRAssignment(manager_id=mgr_a.id, mr_id=mr_a.id),
            ManagerMRAssignment(manager_id=mgr_b.id, mr_id=mr_b.id),
        ]
    )

    terr = Territory(name="North Zone Test", code="TERR-NZ-TEST", headquarters="North HQ", is_active=True)
    db_session.add(terr)
    db_session.flush()

    db_session.add(UserTerritoryAssignment(user_id=mr_a.id, territory_id=terr.id))

    # Customers in MR Alpha's territory: 2 doctors (1 visited, 1 missing), 1 chemist, 1 stockist
    doc1 = Doctor(
        code="DOC-ALPHA-1",
        full_name="Visited Doctor",
        specialization="Cardiology",
        category="A",
        territory_id=terr.id,
        address="Clinic 1, North Zone",
        created_by=mr_a.id,
        created_at=datetime(2026, 12, 1, 10, 0, 0),
    )
    doc2 = Doctor(
        code="DOC-ALPHA-2",
        full_name="Uncovered Doctor",
        specialization="Ortho",
        category="B",
        territory_id=terr.id,
        address="Clinic 2, North Zone",
        created_by=mr_a.id,
        created_at=datetime(2026, 11, 15, 10, 0, 0),
    )
    chem1 = Chemist(
        code="CHM-ALPHA-1",
        shop_name="Alpha Medicos",
        contact_person="Ramesh",
        territory_id=terr.id,
        address="Market Road",
        created_by=mr_a.id,
        created_at=datetime(2026, 12, 2, 11, 0, 0),
    )
    stk1 = Stockist(
        code="STK-ALPHA-1",
        agency_name="Alpha Pharma Distributors",
        contact_person="Suresh",
        territory_id=terr.id,
        address="Industrial Area",
        created_by=admin_user.id,
        created_at=datetime(2026, 11, 10, 9, 0, 0),
    )
    db_session.add_all([doc1, doc2, chem1, stk1])
    db_session.flush()

    # 2 Attendance days for MR Alpha
    att1 = Attendance(
        user_id=mr_a.id,
        date=date(2026, 12, 1),
        status="PRESENT",
        check_in_time=datetime(2026, 12, 1, 4, 0, 0),
        check_out_time=datetime(2026, 12, 1, 12, 30, 0),
        check_in_address="North Gate",
        check_out_address="South Gate",
        check_in_latitude=19.1,
        check_in_longitude=72.8,
        total_work_minutes=510,
    )
    att2 = Attendance(
        user_id=mr_a.id,
        date=date(2026, 12, 2),
        status="PRESENT",
        check_in_time=datetime(2026, 12, 2, 4, 15, 0),
        check_in_address="Central Hub",
        check_in_latitude=19.2,
        check_in_longitude=72.9,
        total_work_minutes=300,
    )
    db_session.add_all([att1, att2])

    # Visits for MR Alpha over 2 working days: 4 Doctor, 2 Chemist, 1 Stockist
    # Expected averages: Doctor = 4/2 = 2.0, Chemist = 2/2 = 1.0, Stockist = 1/2 = 0.5
    visits = [
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 1),
            customer_type="DOCTOR",
            doctor_id=doc1.id,
            call_time=datetime(2026, 12, 1, 5, 0, 0),
            call_purpose="REGULAR",
            remarks="Doc visit 1",
            latitude=19.11,
            longitude=72.81,
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 1),
            customer_type="DOCTOR",
            doctor_id=doc1.id,
            call_time=datetime(2026, 12, 1, 6, 0, 0),
            call_purpose="REMINDER",
            remarks="Doc visit 2",
            latitude=19.12,
            longitude=72.82,
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 2),
            customer_type="DOCTOR",
            doctor_id=doc1.id,
            call_time=datetime(2026, 12, 2, 5, 30, 0),
            call_purpose="REGULAR",
            remarks="Doc visit 3",
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 2),
            customer_type="DOCTOR",
            doctor_id=doc1.id,
            call_time=datetime(2026, 12, 2, 7, 0, 0),
            call_purpose="GROUP",
            remarks="Doc visit 4",
            is_geofence_verified=False,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 1),
            customer_type="CHEMIST",
            chemist_id=chem1.id,
            call_time=datetime(2026, 12, 1, 8, 0, 0),
            call_purpose="REGULAR",
            remarks="Chem visit 1",
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 2),
            customer_type="CHEMIST",
            chemist_id=chem1.id,
            call_time=datetime(2026, 12, 2, 8, 30, 0),
            call_purpose="REGULAR",
            remarks="Chem visit 2",
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
        DcrVisit(
            user_id=mr_a.id,
            dcr_date=date(2026, 12, 2),
            customer_type="STOCKIST",
            stockist_id=stk1.id,
            call_time=datetime(2026, 12, 2, 9, 0, 0),
            call_purpose="REGULAR",
            remarks="Stk visit 1",
            is_geofence_verified=True,
            status="SUBMITTED",
        ),
    ]
    db_session.add_all(visits)
    db_session.commit()

    admin_tok = _token_for(admin_user, "ADMIN")
    mgr_a_tok = _token_for(mgr_a, "MANAGER")
    mgr_b_tok = _token_for(mgr_b, "MANAGER")
    mr_a_tok = _token_for(mr_a, "MR")

    # 1. Manager A sees only themselves and MR Alpha (their team) in the authorized dropdown
    res_mrs_a = client.get(
        "/api/v1/reports/mr-activity/mrs",
        headers={"Authorization": f"Bearer {mgr_a_tok}"},
    )
    assert res_mrs_a.status_code == 200
    assert sorted(m["id"] for m in res_mrs_a.json()) == sorted([mgr_a.id, mr_a.id])
    assert mr_b.id not in {m["id"] for m in res_mrs_a.json()} and mgr_b.id not in {m["id"] for m in res_mrs_a.json()}

    # 2. MR role is forbidden from administrative MR roster
    res_mrs_mr = client.get(
        "/api/v1/reports/mr-activity/mrs",
        headers={"Authorization": f"Bearer {mr_a_tok}"},
    )
    assert res_mrs_mr.status_code == 403

    # 3. Manager B CANNOT access MR Alpha's report (403 REPORT_SCOPE_DENIED)
    res_denied = client.get(
        "/api/v1/reports/mr-activity",
        params={"employee_id": mr_a.id, "from_date": "2026-12-01", "to_date": "2026-12-02"},
        headers={"Authorization": f"Bearer {mgr_b_tok}"},
    )
    assert res_denied.status_code == 403

    # 4. MR Alpha CANNOT access MR Beta's report (403)
    res_mr_denied = client.get(
        "/api/v1/reports/mr-activity",
        params={"employee_id": mr_b.id, "from_date": "2026-12-01", "to_date": "2026-12-02"},
        headers={"Authorization": f"Bearer {mr_a_tok}"},
    )
    assert res_mr_denied.status_code == 403

    # 5. Manager A (and Admin) CAN access MR Alpha's report & verify exact totals & call averages
    res_rep = client.get(
        "/api/v1/reports/mr-activity",
        params={"employee_id": mr_a.id, "from_date": "2026-12-01", "to_date": "2026-12-02"},
        headers={"Authorization": f"Bearer {mgr_a_tok}"},
    )
    assert res_rep.status_code == 200, res_rep.text
    rep = res_rep.json()

    assert rep["header"]["mr_name"] == "MR Alpha"
    assert rep["header"]["employee_code"] == mr_a.employee_code
    assert "North Zone Test" in rep["header"]["territory_name"]

    summary = rep["summary"]
    assert summary["total_doctor_visits"] == 4
    assert summary["new_doctor_visits"] == 1
    assert summary["doctor_call_average"] == 2.0
    assert summary["doctor_call_average_target"] == 8

    assert summary["total_chemist_visits"] == 2
    assert summary["new_chemist_visits"] == 1
    assert summary["chemist_call_average"] == 1.0
    assert summary["chemist_call_average_target"] == 8

    assert summary["total_stockist_visits"] == 1
    assert summary["new_stockist_visits"] == 0
    assert summary["stockist_call_average"] == 0.5
    assert summary["stockist_call_average_target"] == 8

    assert summary["missing_doctor_count"] == 1
    assert summary["total_working_duration_minutes"] == 810

    # Strict parity between summary counts and detailed records
    assert len(rep["doctor_visits"]) == summary["total_doctor_visits"]
    assert len(rep["new_doctors"]) == summary["new_doctor_visits"]
    assert len(rep["chemist_visits"]) == summary["total_chemist_visits"]
    assert len(rep["new_chemists"]) == summary["new_chemist_visits"]
    assert len(rep["stockist_visits"]) == summary["total_stockist_visits"]
    assert len(rep["new_stockists"]) == summary["new_stockist_visits"]
    assert len(rep["missing_doctors"]) == summary["missing_doctor_count"]
    assert len(rep["attendance_records"]) == 2
    assert len(rep["daily_summary"]) == 2

    # Zero POB anywhere in report payload
    assert "pob" not in res_rep.text.lower()

    # 6. Verify Excel multi-sheet export
    res_xlsx = client.get(
        "/api/v1/reports/mr-activity/export",
        params={
            "employee_id": mr_a.id,
            "from_date": "2026-12-01",
            "to_date": "2026-12-02",
            "format": "xlsx",
        },
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert res_xlsx.status_code == 200
    assert res_xlsx.content[:2] == b"PK"
    wb = openpyxl.load_workbook(io.BytesIO(res_xlsx.content))
    assert wb.sheetnames == [
        "MR Summary",
        "Doctor Visits",
        "Chemist Visits",
        "Stockist Visits",
        "Attendance",
        "Daily Activity Summary",
        "Missing Doctors",
    ]
    summary_text = " ".join(
        str(cell.value or "") for row in wb["MR Summary"].iter_rows() for cell in row
    )
    assert "MR Alpha" in summary_text
    assert "pob" not in summary_text.lower()

    # 7. Verify PDF export
    res_pdf = client.get(
        "/api/v1/reports/mr-activity/export",
        params={
            "employee_id": mr_a.id,
            "from_date": "2026-12-01",
            "to_date": "2026-12-02",
            "format": "pdf",
        },
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert res_pdf.status_code == 200
    assert res_pdf.content[:4] == b"%PDF"
    assert len(res_pdf.content) > 1000
