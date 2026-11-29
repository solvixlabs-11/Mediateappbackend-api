"""Tests for shared validation helpers and FastAPI endpoint mobile/form validation."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.common.validators import (
    clean_optional_str,
    normalize_mobile_number,
    require_non_blank,
    validate_date_order,
    validate_indian_mobile,
    validate_landline_or_phone,
    validate_optional_url,
    validate_pan,
    validate_pincode,
)


def _get_admin_token(client: TestClient) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mediatehealthcare.com", "password": "Admin@123"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _get_mr_token(client: TestClient) -> str:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": "mr@mediatehealthcare.com", "password": "Mr@123"},
    )
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


class TestCommonValidators:
    def test_valid_indian_mobile_numbers(self) -> None:
        assert validate_indian_mobile("9876543210") == "9876543210"
        assert validate_indian_mobile("8765432109") == "8765432109"
        assert validate_indian_mobile("7000000001") == "7000000001"
        assert validate_indian_mobile("6999999999") == "6999999999"
        assert validate_indian_mobile("+919876543210", preserve_e164=True) == "+919876543210"
        assert validate_indian_mobile(None, required=False) is None

    @pytest.mark.parametrize(
        "invalid_value",
        [
            "987654321",     # 9 digits
            "98765432101",   # 11 digits
            "1234567890",    # starts with 1
            "5987654321",    # starts with 5
            "98765abc10",    # contains letters
            "+91987654321",  # +91 with 9 digits
            "+911234567890", # +91 starting with 1
        ],
    )
    def test_invalid_indian_mobile_numbers(self, invalid_value: str) -> None:
        with pytest.raises(ValueError):
            validate_indian_mobile(invalid_value)

    def test_normalize_and_other_validators(self) -> None:
        assert normalize_mobile_number("+919876543210", strip_country_code=True) == "9876543210"
        assert clean_optional_str("   ") is None
        assert require_non_blank("  Dr. Roy  ", "Name") == "Dr. Roy"
        with pytest.raises(ValueError):
            require_non_blank("   ", "Name")

        assert validate_landline_or_phone("020-25531000") == "020-25531000"
        with pytest.raises(ValueError):
            validate_landline_or_phone("020-abc123")

        assert validate_pincode("411005") == "411005"
        with pytest.raises(ValueError):
            validate_pincode("41105")

        assert validate_pan("abcde1234f") == "ABCDE1234F"
        with pytest.raises(ValueError):
            validate_pan("INVALID")

        assert validate_optional_url("https://mediatehealthcare.com") == "https://mediatehealthcare.com"
        with pytest.raises(ValueError):
            validate_optional_url("not-a-url")

        validate_date_order(date(2026, 4, 1), date(2026, 4, 10))
        with pytest.raises(ValueError):
            validate_date_order(date(2026, 4, 10), date(2026, 4, 1))


class TestEndpointMobileAndFormValidation:
    @pytest.mark.parametrize(
        "bad_mobile",
        ["987654321", "98765432101", "1234567890", "98765abc10"],
    )
    def test_register_rejects_invalid_mobile(self, client: TestClient, bad_mobile: str) -> None:
        res = client.post(
            "/api/v1/auth/register",
            json={
                "email": f"bad_{bad_mobile}@mediatehealthcare.com",
                "password": "Password@123",
                "full_name": "Validation Tester",
                "phone": bad_mobile,
            },
        )
        assert res.status_code == 422

    @pytest.mark.parametrize(
        "bad_mobile",
        ["987654321", "98765432101", "1234567890", "98765abc10"],
    )
    def test_users_and_customers_reject_invalid_mobile(
        self, client: TestClient, bad_mobile: str
    ) -> None:
        admin_token = _get_admin_token(client)
        headers = {"Authorization": f"Bearer {admin_token}"}

        user_res = client.post(
            "/api/v1/users",
            headers=headers,
            json={
                "email": f"usr_{bad_mobile}@mediatehealthcare.com",
                "full_name": "User Tester",
                "phone": bad_mobile,
                "role_code": "MR",
            },
        )
        assert user_res.status_code == 422

        doc_res = client.post(
            "/api/v1/customers/doctors",
            headers=headers,
            json={"full_name": "Dr. Validator", "phone": bad_mobile},
        )
        assert doc_res.status_code == 422

        chem_res = client.post(
            "/api/v1/customers/chemists",
            headers=headers,
            json={"shop_name": "Validator Pharmacy", "phone": bad_mobile},
        )
        assert chem_res.status_code == 422

        stk_res = client.post(
            "/api/v1/customers/stockists",
            headers=headers,
            json={"agency_name": "Validator Distributors", "phone": bad_mobile},
        )
        assert stk_res.status_code == 422

    def test_hospital_allows_landline_and_rejects_letters(self, client: TestClient) -> None:
        admin_token = _get_admin_token(client)
        headers = {"Authorization": f"Bearer {admin_token}"}

        ok_res = client.post(
            "/api/v1/customers/hospitals",
            headers=headers,
            json={"name": "City General Hospital", "phone": "022-26512345"},
        )
        assert ok_res.status_code == 201, ok_res.text

        bad_res = client.post(
            "/api/v1/customers/hospitals",
            headers=headers,
            json={"name": "Invalid Phone Hospital", "phone": "98765abc10"},
        )
        assert bad_res.status_code == 422

    def test_company_profile_validates_mobile_and_landline(self, client: TestClient) -> None:
        admin_token = _get_admin_token(client)
        headers = {"Authorization": f"Bearer {admin_token}"}

        bad_res = client.put(
            "/api/v1/company-profile",
            headers=headers,
            json={
                "company_name": "Mediate Healthcare Pvt. Ltd.",
                "company_code": "MED-HQ",
                "phone_no": "020-25531000",
                "mobile_no": "1234567890",
            },
        )
        assert bad_res.status_code == 422

        ok_res = client.put(
            "/api/v1/company-profile",
            headers=headers,
            json={
                "company_name": "Mediate Healthcare Pvt. Ltd.",
                "company_code": "MED-HQ",
                "phone_no": "020-25531000",
                "mobile_no": "8765432109",
            },
        )
        assert ok_res.status_code == 200, ok_res.text

    def test_leave_and_financial_year_date_order(self, client: TestClient) -> None:
        admin_token = _get_admin_token(client)
        mr_token = _get_mr_token(client)

        leave_res = client.post(
            "/api/v1/leaves",
            headers={"Authorization": f"Bearer {mr_token}"},
            json={
                "leave_type": "CASUAL",
                "start_date": "2026-12-10",
                "end_date": "2026-12-05",
                "days_count": 1.0,
                "reason": "Family function",
            },
        )
        assert leave_res.status_code == 422

        fy_res = client.post(
            "/api/v1/financial-years",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={
                "name": "FY Invalid",
                "code": "2027-2026",
                "start_date": "2027-04-01",
                "end_date": "2026-03-31",
            },
        )
        assert fy_res.status_code == 422
