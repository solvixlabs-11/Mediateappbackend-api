"""Products, samples and gifts are not part of Mediate MR.

New submissions must never create product/sample/gift rows, even if an old client still sends them, while the
API no longer exposes them.
"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.core.timezone import ist_today
from tests.test_rbac_policy import PUNE, _create_user
from tests.visit_helpers import punch_in

TODAY = ist_today().isoformat()
LEGACY_LINES = [{"product_name": "Legacy brand", "sample_quantity": 2, "gift_quantity": 1, "remarks": "x"}]


def _body(**extra):
    return {
        "dcr_date": TODAY,
        "customer_type": "DOCTOR",
        "latitude": PUNE["latitude"],
        "longitude": PUNE["longitude"],
        "location_accuracy": PUNE["accuracy"],
        "client_uuid": uuid.uuid4().hex,
        **extra,
    }


def test_visit_response_has_no_product_lines(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    punch_in(client, mr, latitude=PUNE["latitude"], longitude=PUNE["longitude"])
    res = client.post("/api/v1/dcr/visits", headers=mr, json=_body())
    assert res.status_code in (200, 201), res.text
    assert "product_details" not in res.json()


def test_old_client_sending_product_lines_is_accepted_and_ignored(client: TestClient, admin_headers: dict[str, str]) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    punch_in(client, mr, latitude=PUNE["latitude"], longitude=PUNE["longitude"])
    res = client.post("/api/v1/dcr/visits", headers=mr, json=_body(product_details=LEGACY_LINES))
    assert res.status_code in (200, 201), res.text  # not a breaking change for old app builds
    assert "product_details" not in res.json()
    detail = client.get(f"/api/v1/dcr/visits/{res.json()['id']}", headers=mr).json()
    assert "product_details" not in detail


def _spec() -> dict:
    from app.main import app

    return app.openapi()


def test_api_contract_has_no_product_sample_gift_inputs() -> None:
    spec = _spec()
    assert not [p for p in spec["paths"] if any(w in p.lower() for w in ("product", "sample", "gift"))]
    assert "product_details" not in spec["components"]["schemas"]["DcrVisitCreate"]["properties"]
    assert "DcrProductDetailCreate" not in spec["components"]["schemas"]
    # nothing else in the contract accepts quantities of samples/gifts either
    for name, schema in spec["components"]["schemas"].items():
        props = schema.get("properties", {})
        assert not {"sample_quantity", "gift_quantity", "samples_count"} & set(props), name


def test_r01_report_no_longer_presents_products_samples_gifts() -> None:
    from app.modules.reports.definitions.r01_dcr_detailed import DcrDetailedReport

    keys = {c.key for c in DcrDetailedReport().get_columns()}
    assert not keys & {"products_promoted", "samples", "gifts"}
    text = (DcrDetailedReport.description + (DcrDetailedReport.__doc__ or "")).lower()
    assert "sample" not in text and "gift" not in text and "product" not in text
