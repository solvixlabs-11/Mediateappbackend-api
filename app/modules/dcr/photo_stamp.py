"""Burn the GPS stamp into a visit photo: a small map with a pin and a "LOCATION DETAILS" panel (latitude,
longitude, address, accuracy, time) drawn at the bottom of the picture, so the saved JPEG itself carries it.

Uses Pillow (already installed: a required dependency of reportlab) and httpx. The map comes from OpenStreetMap
tiles; if they cannot be fetched (no internet, timeout) the box says "Map unavailable" and the rest of the stamp
is still drawn. Nothing here invents a location or an address.
"""

from __future__ import annotations

import io
import math
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps
from sqlalchemy import inspect
from sqlalchemy.orm import Session

MAX_SIDE = 1600
MAX_PHOTO_BYTES = 10 * 1024 * 1024  # of the uploaded file; the whole request may be MAX_UPLOAD_BODY_BYTES (config.py)
MAX_PHOTO_PIXELS = 64_000_000  # checked before decoding: a small file can unpack to gigabytes (phones: 12-50 MP)
TILE = 256
ZOOM = 16
_FONTS = Path(__file__).resolve().parents[1] / "reports" / "fonts"
_IST = timezone(timedelta(hours=5, minutes=30))


class InvalidPhoto(ValueError):
    """The upload is not a picture Pillow can read."""


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(_FONTS / ("UnicodeSansBold.ttf" if bold else "UnicodeSans.ttf")), size)
    except OSError:  # pragma: no cover - fonts ship with the repo
        return ImageFont.load_default()


def fetch_tile(z: int, x: int, y: int) -> Image.Image | None:
    """One OpenStreetMap tile, or None. Kept separate so tests can replace it (no network in tests)."""
    try:
        res = httpx.get(
            f"https://tile.openstreetmap.org/{z}/{x}/{y}.png",
            headers={"User-Agent": "MediateMR-visit-photo/1.0"},
            timeout=4.0,
        )
        res.raise_for_status()
        return Image.open(io.BytesIO(res.content)).convert("RGB")
    except Exception:
        return None


def _map_image(lat: float, lng: float, size: int) -> Image.Image | None:
    """A size x size map centred on the point (zoom 16), or None when no tile could be loaded."""
    if not (math.isfinite(lat) and math.isfinite(lng)) or abs(lat) > 85 or (lat == 0 and lng == 0):
        return None
    scale = TILE * 2**ZOOM
    px = (lng + 180) / 360 * scale
    rad = math.radians(lat)
    py = (1 - math.log(math.tan(rad) + 1 / math.cos(rad)) / math.pi) / 2 * scale
    # draw at tile resolution around the point, then scale to the box (one tile ~ the size of a phone map preview)
    span = TILE
    ox, oy = px - span / 2, py - span / 2
    canvas = Image.new("RGB", (span, span), (223, 227, 238))
    got = False
    max_t = 2**ZOOM
    for ty in range(math.floor(oy / TILE), math.floor((oy + span) / TILE) + 1):
        for tx in range(math.floor(ox / TILE), math.floor((ox + span) / TILE) + 1):
            if not 0 <= ty < max_t:
                continue
            tile = fetch_tile(ZOOM, tx % max_t, ty)
            if tile is not None:
                canvas.paste(tile, (round(tx * TILE - ox), round(ty * TILE - oy)))
                got = True
    if not got:
        return None
    return canvas.resize((size, size), Image.LANCZOS)


def _draw_pin(draw: ImageDraw.ImageDraw, cx: int, tip_y: int, r: int) -> None:
    cy = tip_y - int(r * 2.2)
    draw.polygon([(cx - int(r * 0.85), cy + int(r * 0.5)), (cx + int(r * 0.85), cy + int(r * 0.5)), (cx, tip_y)],
                 fill=(229, 57, 53))
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(229, 57, 53), outline=(150, 20, 20), width=max(1, r // 6))
    draw.ellipse([cx - r // 3, cy - r // 3, cx + r // 3, cy + r // 3], fill=(120, 10, 10))


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, width: int, max_lines: int) -> list[str]:
    lines: list[str] = []
    for paragraph in text.replace(",", ", ").split("\n"):
        words, line = paragraph.split(), ""
        for word in words:
            test = f"{line} {word}".strip()
            if draw.textlength(test, font=font) <= width:
                line = test
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" ,") + "…"
    return lines


def stamp_visit_photo(
    content: bytes,
    *,
    latitude: float | None,
    longitude: float | None,
    address: str | None,
    accuracy: float | None,
    captured_at: datetime | None,
) -> bytes:
    """Return a new JPEG: the photo (upright, long side at most 1600 px, metadata removed) with the stamp."""
    try:
        img = Image.open(io.BytesIO(content), formats=["JPEG"])
        if img.width * img.height > MAX_PHOTO_PIXELS:
            raise InvalidPhoto(f"The visit photo is larger than {MAX_PHOTO_PIXELS // 1_000_000} megapixels.")
        img = ImageOps.exif_transpose(img).convert("RGB")
    except InvalidPhoto:
        raise
    except Exception as exc:
        raise InvalidPhoto("The visit photo could not be read as an image.") from exc
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    w, h = img.size
    base = min(w, h)

    pad = max(8, base // 60)
    box = max(90, int(base * 0.30))  # map square
    panel_w = min(int(w * 0.62), w - box - 3 * pad)
    title_f, text_f, small_f = _font(max(12, box // 9), True), _font(max(11, box // 10)), _font(max(10, box // 12))

    draw = ImageDraw.Draw(img, "RGBA")
    has_loc = latitude is not None and longitude is not None
    lines = [("Lat:", f"{latitude:.6f}" if has_loc else "unavailable"),
             ("Lng:", f"{longitude:.6f}" if has_loc else "unavailable")]
    addr = (address or "").strip() or "Address unavailable"
    when = (captured_at or datetime.now(UTC))
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    footer = when.astimezone(_IST).strftime("%d %b %Y %H:%M IST")
    if accuracy is not None and accuracy > 0:
        footer += f"  ·  ±{round(accuracy)} m"

    line_h = int(text_f.size * 1.25)
    addr_lines = _wrap(draw, addr, text_f, panel_w - 2 * pad, 4)
    panel_h = int(title_f.size * 1.5) + line_h * (len(lines) + len(addr_lines)) + int(small_f.size * 1.5) + 2 * pad
    panel_h = max(panel_h, box)

    # map, bottom-left
    mx, my = pad, h - pad - box
    tiles = _map_image(latitude, longitude, box) if has_loc else None
    if tiles is not None:
        img.paste(tiles, (mx, my))
        _draw_pin(draw, mx + box // 2, my + box // 2, max(6, box // 14))
        draw.text((mx + box - 2, my + box - 2), "© OpenStreetMap", font=_font(max(8, box // 16)),
                  fill=(40, 40, 40), anchor="rd")
    else:
        draw.rectangle([mx, my, mx + box, my + box], fill=(223, 227, 238))
        draw.text((mx + box // 2, my + box // 2), "Map unavailable", font=small_f, fill=(80, 80, 80), anchor="mm")
    draw.rectangle([mx, my, mx + box, my + box], outline=(255, 255, 255), width=2)

    # details panel, to the right of the map
    px, py = mx + box + pad, h - pad - panel_h
    draw.rectangle([px, py, px + panel_w, h - pad], fill=(0, 0, 0, 175))
    y = py + pad
    draw.text((px + pad, y), "LOCATION DETAILS", font=title_f, fill=(79, 172, 255))
    y += int(title_f.size * 1.5)
    for label, value in lines:
        draw.text((px + pad, y), label, font=text_f, fill=(79, 172, 255))
        draw.text((px + pad + int(draw.textlength("Lng: ", font=text_f)) + 4, y), value, font=text_f, fill="white")
        y += line_h
    for line in addr_lines:
        draw.text((px + pad, y), line, font=text_f, fill="white")
        y += line_h
    draw.text((px + pad, y + 2), footer, font=small_f, fill=(220, 220, 220))

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85, optimize=True)  # no EXIF is written
    return out.getvalue()


_TABLE_STATE: dict[str, tuple[bool, float]] = {}


def photos_table_ready(db: Session) -> bool:
    """True when the ``dcr_visit_photos`` table exists (migration ``z0b1c2d3e4f5`` applied).

    Until it is applied, visits keep working without photos instead of failing. "Present" is remembered for good;
    "missing" is checked again after a minute, so applying the migration takes effect without a restart."""
    bind = db.get_bind()
    key = str(bind.url)
    known = _TABLE_STATE.get(key)
    if known and (known[0] or time.monotonic() - known[1] < 60):
        return known[0]
    try:
        present = inspect(bind).has_table("dcr_visit_photos")
    except Exception:
        present = False
    _TABLE_STATE[key] = (present, time.monotonic())
    return present
