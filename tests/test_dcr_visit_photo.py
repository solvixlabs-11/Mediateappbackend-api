"""The photo taken during a visit: stored through Files, linked to that visit, scoped like the visit."""

# ruff: noqa: F811
from __future__ import annotations

import io
import uuid

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.modules.dcr import photo_stamp
from tests.test_customer_isolation import Team, _make, _visit, team  # noqa: F401


def _jpeg(size: tuple[int, int] = (1200, 900), colour: tuple[int, int, int] = (200, 200, 200)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, format="JPEG")
    return out.getvalue()


JPEG = _jpeg()
TILE_GREEN = (0, 200, 0)


@pytest.fixture(autouse=True)
def _no_network_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """Map tiles come from a fake (a plain green tile) instead of OpenStreetMap."""
    monkeypatch.setattr(photo_stamp, "fetch_tile", lambda z, x, y: Image.new("RGB", (256, 256), TILE_GREEN))


def _upload(client: TestClient, headers: dict, vid: int, *, data: bytes = JPEG, key: str | None = None, **extra):
    return client.post(
        f"/api/v1/dcr/visits/{vid}/photo", headers=headers,
        files={"file": ("visit.jpg", io.BytesIO(data), "image/jpeg")},
        data={"client_upload_uuid": key or uuid.uuid4().hex, "latitude": "19.07", "longitude": "72.87",
              "location_accuracy": "12", "captured_at": "2026-12-15T10:00:00Z", **extra},
    )


def _make_visit(client: TestClient, headers: dict, ctype: str) -> int:
    cid = _make(client, headers, ctype)
    res = _visit(client, headers, ctype, cid)
    assert res.status_code in (200, 201), res.text
    return int(res.json()["id"])


@pytest.mark.parametrize("ctype", ["DOCTOR", "CHEMIST", "STOCKIST"])
def test_photo_is_linked_to_the_visit_for_every_customer_type(client: TestClient, team: Team, ctype: str) -> None:
    vid = _make_visit(client, team.mr_a, ctype)
    assert client.get(f"/api/v1/dcr/visits/{vid}", headers=team.mr_a).json()["photo"] is None
    res = _upload(client, team.mr_a, vid, address_text="Andheri East")
    assert res.status_code == 201, res.text
    photo = res.json()["photo"]
    assert photo["address_text"] == "Andheri East" and photo["latitude"] == 19.07
    # the detail and the list both carry it, and the picture downloads as the same bytes
    assert client.get(f"/api/v1/dcr/visits/{vid}", headers=team.mr_a).json()["photo"]["file_id"] == photo["file_id"]
    listed = client.get("/api/v1/dcr/visits", headers=team.mr_a).json()
    assert next(v for v in listed if v["id"] == vid)["photo"]["file_id"] == photo["file_id"]
    saved = None
    for who in (team.mr_a, team.mgr_a, team.admin):
        got = client.get(photo["file_url"], headers=who)
        assert got.status_code == 200 and got.headers["content-type"] == "image/jpeg"
        saved = got.content
    assert saved != JPEG  # the stored picture is the stamped one, not the raw upload


def test_photo_is_private_to_the_visit_chain(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    photo = _upload(client, team.mr_a, vid).json()["photo"]
    for outsider in (team.mr_b, team.mr_c, team.mgr_b):
        assert client.get(photo["file_url"], headers=outsider).status_code == 404
    assert client.get(photo["file_url"]).status_code in (401, 403, 404)


def test_only_the_owner_adds_a_photo_and_only_once(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    assert _upload(client, team.mr_b, vid).status_code == 404  # someone else's visit looks like "not found"
    assert _upload(client, team.mgr_a, vid).status_code == 404
    key = uuid.uuid4().hex
    first = _upload(client, team.mr_a, vid, key=key)
    assert first.status_code == 201
    again = _upload(client, team.mr_a, vid, key=key)  # a retry of the same upload: same photo, no duplicate
    assert again.status_code == 201 and again.json()["photo"]["file_id"] == first.json()["photo"]["file_id"]
    assert _upload(client, team.mr_a, vid).status_code == 409  # a different photo is refused


def test_only_a_real_jpeg_is_accepted(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    assert _upload(client, team.mr_a, vid, data=b"%PDF-1.4 not an image").status_code == 400
    assert client.get(f"/api/v1/dcr/visits/{vid}", headers=team.mr_a).json()["photo"] is None
    assert _upload(client, team.mr_a, 999999).status_code == 404


def _close(a: tuple, b: tuple, tol: int = 40) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=False))


def test_the_gps_stamp_is_burned_into_the_saved_image(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "CHEMIST")
    photo = _upload(client, team.mr_a, vid, data=_jpeg((2400, 1800)), address_text="793 Chanakyapuri, Ahmedabad").json()["photo"]
    img = Image.open(io.BytesIO(client.get(photo["file_url"], headers=team.mr_a).content)).convert("RGB")
    w, h = img.size
    assert max(w, h) == 1600  # resized for upload size
    assert not img.getexif()  # no EXIF metadata kept
    pad, box = max(8, min(w, h) // 60), max(90, int(min(w, h) * 0.30))
    # bottom-left: the map tile (green here) with the red pin in its centre
    assert _close(img.getpixel((pad + 10, h - pad - 10)), TILE_GREEN)
    cx, cy = pad + box // 2, h - pad - box // 2
    assert any(_close(img.getpixel((cx, cy - d)), (229, 57, 53)) for d in range(4, box // 6))
    # to its right: the dark LOCATION DETAILS panel, the top of the photo is untouched
    assert sum(img.getpixel((pad + box + pad + 4, h - pad - 4))) < 300  # dark translucent panel over light grey
    assert _close(img.getpixel((w // 2, 20)), (200, 200, 200))


def test_without_internet_the_stamp_still_says_where_and_when(client: TestClient, team: Team,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(photo_stamp, "fetch_tile", lambda z, x, y: None)
    vid = _make_visit(client, team.mr_a, "STOCKIST")
    res = _upload(client, team.mr_a, vid)
    assert res.status_code == 201, res.text
    img = Image.open(io.BytesIO(client.get(res.json()["photo"]["file_url"], headers=team.mr_a).content)).convert("RGB")
    w, h = img.size
    pad = max(8, min(w, h) // 60)
    assert _close(img.getpixel((pad + 10, h - pad - 10)), (223, 227, 238), 10)  # grey "Map unavailable" box


def test_a_corrupt_jpeg_is_refused(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    assert _upload(client, team.mr_a, vid, data=b"\xff\xd8\xff\xe0broken").status_code == 400


def test_visits_keep_working_before_the_photo_table_exists(client: TestClient, team: Team,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """A database without migration z0b1c2d3e4f5: visits are saved and listed as before; only the photo is refused."""
    from app.modules.dcr import service as dcr_service

    monkeypatch.setattr(dcr_service, "photos_table_ready", lambda db: False)
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    assert client.get(f"/api/v1/dcr/visits/{vid}", headers=team.mr_a).json()["photo"] is None
    assert any(v["id"] == vid for v in client.get("/api/v1/dcr/visits", headers=team.mr_a).json())
    res = _upload(client, team.mr_a, vid)
    assert res.status_code == 503
    assert res.headers["X-Error-Code"] == "VISIT_PHOTOS_NOT_ENABLED"


@pytest.mark.parametrize(("ctype", "metric"), [
    ("DOCTOR", "doctor_visits"), ("CHEMIST", "chemist_visits"), ("STOCKIST", "stockist_visits"),
])
def test_dashboard_visit_rows_point_to_their_own_visit_and_photo(
    client: TestClient, team: Team, ctype: str, metric: str,
) -> None:
    """Admin's dashboard drill-down: each row names its visit, so the right photo opens."""
    with_photo = _make_visit(client, team.mr_a, ctype)
    without_photo = _make_visit(client, team.mr_a, ctype)
    file_id = _upload(client, team.mr_a, with_photo).json()["photo"]["file_id"]

    day = client.get(f"/api/v1/dcr/visits/{with_photo}", headers=team.admin).json()["dcr_date"]
    res = client.get(
        f"/api/v1/dashboard/visits-summary/{team.id_a}/metrics/{metric}",
        headers=team.admin, params={"from": day, "to": day},
    )
    assert res.status_code == 200, res.text
    rows = {r["visit_id"]: r for r in res.json()["rows"]}
    assert rows[with_photo]["has_photo"] is True and rows[without_photo]["has_photo"] is False
    assert all(str(vid) == r["id"] for vid, r in rows.items())

    # opening the row's visit gives that visit's photo, and the picture downloads for Admin
    opened = client.get(f"/api/v1/dcr/visits/{with_photo}", headers=team.admin).json()
    assert opened["photo"]["file_id"] == file_id
    assert client.get(opened["photo"]["file_url"], headers=team.admin).status_code == 200
    assert client.get(f"/api/v1/dcr/visits/{without_photo}", headers=team.admin).json()["photo"] is None


def test_dashboard_visit_rows_without_photo_table(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    monkeypatch.setattr(photo_stamp, "photos_table_ready", lambda db: False)
    day = client.get(f"/api/v1/dcr/visits/{vid}", headers=team.admin).json()["dcr_date"]
    res = client.get(
        f"/api/v1/dashboard/visits-summary/{team.id_a}/metrics/doctor_visits",
        headers=team.admin, params={"from": day, "to": day},
    )
    assert res.status_code == 200, res.text
    assert [r["has_photo"] for r in res.json()["rows"] if r["visit_id"] == vid] == [False]


# ---------------------------------------------------------------------- upload limits
MB = 1024 * 1024


def _padded(total: int) -> bytes:
    """A valid JPEG of exactly ``total`` bytes (decoders ignore what follows the end marker)."""
    return JPEG + b"\0" * (total - len(JPEG))


def test_photo_above_the_json_limit_is_accepted(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    res = _upload(client, team.mr_a, vid, data=_padded(3 * MB))
    assert res.status_code == 201, res.text
    saved = client.get(res.json()["photo"]["file_url"], headers=team.mr_a).content
    assert len(saved) < MB  # what is stored is still the re-encoded, resized picture


def test_photo_size_boundaries(client: TestClient, team: Team) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    over = _upload(client, team.mr_a, vid, data=_padded(photo_stamp.MAX_PHOTO_BYTES + 1))
    assert over.status_code == 400 and "10 MB" in over.json()["detail"]
    far_over = _upload(client, team.mr_a, vid, data=_padded(13 * MB))  # refused before it reaches the endpoint
    assert far_over.status_code == 413 and far_over.json()["code"] == "PAYLOAD_TOO_LARGE"
    assert _upload(client, team.mr_a, vid, data=_padded(photo_stamp.MAX_PHOTO_BYTES)).status_code == 201


def test_photo_with_too_many_pixels_is_refused_before_decoding(
    client: TestClient, team: Team, monkeypatch: pytest.MonkeyPatch
) -> None:
    vid = _make_visit(client, team.mr_a, "DOCTOR")
    monkeypatch.setattr(photo_stamp, "MAX_PHOTO_PIXELS", 1_000_000)  # JPEG is 1200 x 900
    res = _upload(client, team.mr_a, vid)
    assert res.status_code == 400 and "megapixels" in res.json()["detail"]


@pytest.mark.parametrize("path", ["/api/v1/customers/import?entity_type=DOCTOR", "/api/v1/dcr/visits", "/api/v1/dcr/visits/1/photo/x"])
def test_other_routes_keep_the_small_limit(client: TestClient, team: Team, path: str) -> None:
    assert client.post(path, headers=team.admin, content=b"x" * (2 * MB)).status_code == 413
