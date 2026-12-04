"""Products, samples and gifts are not part of Mediate MR.

New submissions must never create product/sample/gift rows, even if an old client still sends them, while the
historical rows already stored for old visits stay retrievable (read only).
"""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.dcr.models import DcrProductDetail
from tests.test_rbac_policy import PUNE, _create_user

TODAY = dt.date.today().isoformat()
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


def _line_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(DcrProductDetail)) or 0


def test_new_visit_creates_no_product_lines(client: TestClient, admin_headers: dict[str, str], db_session: Session) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    before = _line_count(db_session)
    res = client.post("/api/v1/dcr/visits", headers=mr, json=_body())
    assert res.status_code in (200, 201), res.text
    assert res.json()["product_details"] == []
    db_session.expire_all()
    assert _line_count(db_session) == before


def test_old_client_sending_product_lines_is_accepted_but_nothing_is_stored(
    client: TestClient, admin_headers: dict[str, str], db_session: Session
) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    before = _line_count(db_session)
    res = client.post("/api/v1/dcr/visits", headers=mr, json=_body(product_details=LEGACY_LINES))
    assert res.status_code in (200, 201), res.text  # not a breaking change for old app builds
    assert res.json()["product_details"] == []
    detail = client.get(f"/api/v1/dcr/visits/{res.json()['id']}", headers=mr).json()
    assert detail["product_details"] == []
    db_session.expire_all()
    assert _line_count(db_session) == before


def test_historical_lines_stay_retrievable_read_only(client: TestClient, admin_headers: dict[str, str], db_session: Session) -> None:
    _, _, mr = _create_user(client, admin_headers, "MR")
    visit_id = client.post("/api/v1/dcr/visits", headers=mr, json=_body()).json()["id"]
    # A row that was stored before the removal (written straight to the isolated test DB).
    db_session.add(DcrProductDetail(dcr_visit_id=visit_id, product_name="Legacy brand", sample_quantity=2, gift_quantity=1))
    db_session.commit()
    detail = client.get(f"/api/v1/dcr/visits/{visit_id}", headers=mr)
    assert detail.status_code == 200
    assert [(p["product_name"], p["sample_quantity"], p["gift_quantity"]) for p in detail.json()["product_details"]] == [
        ("Legacy brand", 2, 1)
    ]
    # the list endpoint keeps working with historical rows present
    assert client.get("/api/v1/dcr/visits", headers=mr).status_code == 200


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
        if name == "DcrProductDetailResponse":
            continue  # historical, read only
        props = schema.get("properties", {})
        assert not {"sample_quantity", "gift_quantity", "samples_count"} & set(props), name


def test_r01_report_no_longer_presents_products_samples_gifts() -> None:
    from app.modules.reports.definitions.r01_dcr_detailed import DcrDetailedReport

    keys = {c.key for c in DcrDetailedReport().get_columns()}
    assert not keys & {"products_promoted", "samples", "gifts"}
    text = (DcrDetailedReport.description + (DcrDetailedReport.__doc__ or "")).lower()
    assert "sample" not in text and "gift" not in text and "product" not in text
