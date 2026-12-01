from __future__ import annotations
import json
import math
import time
from pathlib import Path
import requests
import config

SF_NEIGHBORHOODS_URL = "https://data.sfgov.org/resource/j2bu-swwd.geojson"


def get_sf_neighborhoods(cache_dir: Path | None = None) -> dict:
    """Download and cache SF Analysis Neighborhoods GeoJSON."""
    base = cache_dir or getattr(config, "RAW_DIR", Path("data/raw"))
    base.mkdir(parents=True, exist_ok=True)
    cache_file = base / "sf_neighborhoods.geojson"
    if cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    headers = {"User-Agent": f"SafeStay-CS4371/1.0 ({config.CONTACT_EMAIL})"}
    resp = requests.get(SF_NEIGHBORHOODS_URL, headers=headers, timeout=60)
    resp.raise_for_status()
    data = resp.json()
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    time.sleep(1)
    return data


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    """Ray-casting point-in-polygon check for a single linear ring."""
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[(i + 1) % n][0], ring[(i + 1) % n][1]
        if ((y1 > lat) != (y2 > lat)) and (
            lon < (x2 - x1) * (lat - y1) / ((y2 - y1) or 1e-12) + x1
        ):
            inside = not inside
    return inside


def _point_in_polygon(lon: float, lat: float, polygon_coords: list) -> bool:
    """Check outer ring and subtract any interior holes."""
    if not polygon_coords or not _point_in_ring(lon, lat, polygon_coords[0]):
        return False
    for hole in polygon_coords[1:]:
        if _point_in_ring(lon, lat, hole):
            return False
    return True


def find_neighborhood(lat: float, lon: float, geojson: dict) -> str | None:
    """Return the SF analysis_neighborhood name containing (lat, lon)."""
    for feat in geojson.get("features", []):
        props = feat.get("properties", {})
        name = props.get("nhood") or props.get("analysis_neighborhood") or props.get("name")
        geom = feat.get("geometry", {})
        gtype = geom.get("type")
        coords = geom.get("coordinates", [])
        if gtype == "Polygon":
            if _point_in_polygon(lon, lat, coords):
                return name
        elif gtype == "MultiPolygon":
            for poly in coords:
                if _point_in_polygon(lon, lat, poly):
                    return name
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometers between two (lat, lon) points."""
    r = 6371.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))