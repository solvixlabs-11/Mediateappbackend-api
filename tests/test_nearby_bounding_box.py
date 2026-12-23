"""/customers/nearby SQL bounding-box pre-filter: it must never drop a row the Haversine check would keep."""

from __future__ import annotations

import math
import random

from app.modules.customers.models import Chemist
from app.modules.customers.service import (
    CustomerService,
    haversine_distance_meters,
    nearby_bounding_box,
)
from tests.conftest import TestingSessionLocal as SessionLocal

R = 6371000.0


def _destination(lat: float, lon: float, bearing_deg: float, dist_m: float) -> tuple[float, float]:
    """Point ``dist_m`` metres from (lat, lon) along ``bearing_deg`` (great circle)."""
    d, b = dist_m / R, math.radians(bearing_deg)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def _in_box(box, lat: float, lon: float) -> bool:
    min_lat, max_lat, min_lon, max_lon = box
    if not (min_lat <= lat <= max_lat):
        return False
    return min_lon is None or min_lon <= lon <= max_lon


def test_box_contains_every_point_within_the_radius() -> None:
    rng = random.Random(20261223)
    centres = [(19.0115, 72.8845), (0.0, 0.0), (-33.9, 18.4), (60.17, 24.94), (78.2, 15.6), (-77.8, 166.7),
               (89.9, 0.0), (10.0, 179.99), (-10.0, -179.99)]
    for lat, lon in centres:
        for radius in (50.0, 2000.0, 50000.0):
            box = nearby_bounding_box(lat, lon, radius)
            assert box is not None
            for _ in range(400):
                plat, plon = _destination(lat, lon, rng.uniform(0, 360), radius * math.sqrt(rng.random()))
                if haversine_distance_meters(lat, lon, plat, plon) <= radius:
                    assert _in_box(box, plat, plon), (lat, lon, radius, plat, plon)
            for bearing in range(0, 360, 5):  # exactly on the circle
                plat, plon = _destination(lat, lon, bearing, radius)
                if haversine_distance_meters(lat, lon, plat, plon) <= radius:
                    assert _in_box(box, plat, plon), (lat, lon, radius, bearing)


def test_box_falls_back_safely() -> None:
    assert nearby_bounding_box(91.0, 0.0, 2000) is None  # invalid centre -> no pre-filter
    assert nearby_bounding_box(0.0, 181.0, 2000) is None
    assert nearby_bounding_box(float("nan"), 0.0, 2000) is None
    assert nearby_bounding_box(89.99, 0.0, 50000)[2:] == (None, None)  # reaches the pole: latitude-only
    assert nearby_bounding_box(0.0, 179.9, 50000)[2:] == (None, None)  # crosses 180 degrees: latitude-only
    min_lat, max_lat, min_lon, max_lon = nearby_bounding_box(19.0, 72.8, 2000)
    assert min_lat < 19.0 < max_lat and min_lon < 72.8 < max_lon
    assert max_lat - min_lat < 0.05 and max_lon - min_lon < 0.05  # a real reduction, not a no-op


def test_nearby_returns_exactly_the_haversine_matches() -> None:
    centre, radius = (19.0115, 72.8845), 2000.0
    placed = []
    for bearing in range(0, 360, 30):
        placed.append(_destination(*centre, bearing, radius * 0.999))  # just inside
        placed.append(_destination(*centre, bearing + 15, radius * 1.01))  # just outside
    placed.append((centre[0], centre[1] + 360.0))  # out-of-range stored longitude: Haversine still says 0 m
    placed.append((centre[0] + 0.5, centre[1]))  # far away (~55 km)
    with SessionLocal() as db:
        rows = [
            Chemist(code=f"NBBOX-{i}", shop_name=f"Box Test {i}", latitude=lat, longitude=lon, is_active=True)
            for i, (lat, lon) in enumerate(placed)
        ]
        db.add_all(rows)
        db.commit()
        try:
            got = CustomerService(db).get_nearby_customers(*centre, radius_meters=radius, current_user=None)
            got_ids = {g.id for g in got if g.customer_type == "CHEMIST"}
            every = db.query(Chemist).filter(
                Chemist.is_active == True, Chemist.is_deleted == False,  # noqa: E712
                Chemist.latitude.isnot(None), Chemist.longitude.isnot(None),
            ).all()
            expected = {c.id for c in every if haversine_distance_meters(*centre, c.latitude, c.longitude) <= radius}
            assert got_ids == expected
            mine = {r.id for r in rows}
            assert len(got_ids & mine) == 13  # 12 just inside + the +360 degree one
            assert [g.distance_meters for g in got] == sorted(g.distance_meters for g in got)
        finally:
            for r in rows:
                db.delete(r)
            db.commit()
