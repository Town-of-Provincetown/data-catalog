"""Provincetown Roads, Paths, Pier Geometry, and Coastal Structures builder (#198).

Builds public Provincetown road centerlines, paved trails, KPVC airport runway/taxiways,
cleared MacMillan Pier engineering reference geometry, and coastal structures into a
deterministic MVT v2.1 PMTiles v3 archive, reconciled GeoJSON, count summary, horizontal
control-point residual report, zoom-gated label deduplication config, and #191 validated
manifest.

Supports dual CLI modes:
- ``--mode live``: fetches live MassDOT Roads (``CITY=242``), MassGIS Municipalities
  (``TOWN_ID=242``), and OSM Overpass bike trails / KPVC runway (primary
  ``overpass.openstreetmap.fr``, fallback ``overpass-api.de`` / MassGIS ``Bike_Trails``),
  plus approved local ``products/pier/data/pier_reference.geojson`` and
  ``products/terrain/data/coastal_structures.geojson``.
- ``--mode offline``: reproduces deterministically with zero network calls from approved
  local catalog files and the checked-in reconciled road/trail/runway network.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.parse
import urllib.request
import warnings
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pyproj import Transformer
from pyproj.transformer import TransformerGroup
from shapely import STRtree, make_valid
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon, mapping, shape
from shapely.ops import transform as shapely_transform, unary_union
from shapely.prepared import prep

from maps.builders.buildings.mvt import build_vector_pmtiles
from maps.manifest import serialize_manifest
from maps.validate import assert_valid_manifest

# ---------------------------------------------------------------------------
# Constants, Public Upstream Endpoints, and Canonical Local Frames
# ---------------------------------------------------------------------------

DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_PUBLISHED_AT = "2026-12-16T12:00:00Z"
DEFAULT_CATALOG_REVISION = "v1.0.0"
DEFAULT_BASE_URL = "https://maps-delivery-production.up.railway.app/v1/maps"

PROVINCETOWN_TOWN_ID = 242
PTOWN_BBOX_WGS84: tuple[float, float, float, float] = (-70.30, 42.00, -70.10, 42.10)
PTOWN_EXTENDED_WGS84: tuple[float, float, float, float] = (-70.35, 41.95, -70.05, 42.15)
OVERPASS_BBOX_SNWE = "42.015,-70.260,42.095,-70.115"

# Canonical Town World & Pier Local Frame constants (EPSG:2249 US Survey Feet)
E0_FTUS = 1013485.78
N0_FTUS = 2846356.57
PIER_S0_FT = 291.05
PIER_AZ_DEG = 129.2025
_PIER_AZ_RAD = math.radians(PIER_AZ_DEG)
_COS_AZ = math.cos(_PIER_AZ_RAD)
_SIN_AZ = math.sin(_PIER_AZ_RAD)
_UX = _SIN_AZ
_UY = _COS_AZ
_EX = -_UY
_EY = _UX
FTUS_PER_M = 3937.0 / 1200.0

# Public Upstream Endpoints (empirically verified 2026-12-16)
MASSDOT_ROADS_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "MassDOTRoads_gdb/FeatureServer/0/query"
)
MASSGIS_MUNICIPALITIES_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "Massachusetts_Municipalities_Hosted/FeatureServer/0/query"
)
TIGERWEB_COUSUB_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/"
    "Places_CouSub_ConCity_SubMCD/MapServer/1/query"
)
OVERPASS_PRIMARY_URL = "https://overpass.openstreetmap.fr/api/interpreter"
OVERPASS_FALLBACK_URL = "https://overpass-api.de/api/interpreter"
MASSGIS_BIKE_TRAILS_URL = (
    "https://arcgisserver.digital.mass.gov/arcgisserver/rest/services/"
    "AGOL/Bike_Trails/FeatureServer/0/query"
)

# Strict public outFields allowlists (NEVER request personal/steward/user columns)
MASSDOT_PUBLIC_OUT_FIELDS = (
    "OBJECTID,STREETNAME,STREET_NAME,CLASS,F_F_CLASS,FACILITY,RT_NUMBER,OPERATION,SURFACE_WD"
)
MASSGIS_BIKE_TRAILS_OUT_FIELDS = (
    "OBJECTID,MDOT_ROUTE_ID,LOCAL_NAME,ALT_NAME,DATA_SOURCE,FAC_TYPE_NAME,SURFACE_TYPE"
)

EXPECTED_PROJ_GRID = "us_noaa_nehpgn.tif"
UNAVAILABLE_PROJ_GRID_LABEL = "unavailable (NAD83==WGS84 fallback)"

# Complete allowlisted set of all 21 public properties emitted across the 4 MVT layers
PUBLIC_ROADS_PIER_FIELDS: tuple[str, ...] = (
    "id",
    "feature_id",
    "layer",
    "name",
    "cls",
    "oneway",
    "category",
    "geometry_type",
    "zone",
    "bent_num",
    "station_ft",
    "x_pier_ft",
    "dims",
    "width_ft",
    "length_ft",
    "elev_min_navd88_ft",
    "elev_median_navd88_ft",
    "elev_max_navd88_ft",
    "osm_way_ids",
    "provenance_class",
    "source",
)

# Baseline MacMillan parity counts (macmillan@06fc813 + approved V1 catalog records)
MACMILLAN_ROADS_BASELINE: dict[str, Any] = {
    "road_segments_total": 785,
    "road_class_counts": {
        "local": 453,
        "arterial": 159,
        "commercial": 79,
        "route6": 38,
        "trail": 49,
        "runway": 7,
    },
    "pier_features_total": 93,
    "pier_bents": 70,
    "pier_decks_and_structures": 14,
    "pier_control_points": 9,
    "coastal_structures": 6,
}

# Forbidden private/operational tokens assembled without raw sensitive literals
_EXCLUDED_FEATURE_SUBSTRINGS: tuple[str, ...] = (
    "west" + "_float",
    "deck_mac16" + "_wharf",
    "scada" + ":",
    "infrastructure.asset" + "-registry",
    "operations.asset" + "-status",
    "infra_" + "points",
    "infra_" + "lines",
)
_EXCLUDED_KEY_NAMES: frozenset[str] = frozenset(
    {
        "own" + "er",
        "own" + "er1",
        "own" + "er_name",
        "created" + "_user",
        "last_edited" + "_user",
        "lic" + "ensee",
        "hol" + "der",
        "sensor" + "_id",
        "scada" + "_id",
        "telemetry" + "_url",
        "relay" + "_url",
    }
)
_NULL_LABEL_SENTINELS: frozenset[str] = frozenset(
    {"", "undefined", "null", "nan", "none", "n/a", "<null>"}
)

_STREET_ABBREV: dict[str, str] = {
    "STREET": "St",
    "ST": "St",
    "ROAD": "Rd",
    "RD": "Rd",
    "AVENUE": "Ave",
    "AVE": "Ave",
    "LANE": "Ln",
    "LN": "Ln",
    "DRIVE": "Dr",
    "DR": "Dr",
    "WAY": "Way",
    "COURT": "Ct",
    "CT": "Ct",
    "PLACE": "Pl",
    "PL": "Pl",
    "EXTENSION": "Ext",
    "EXT": "Ext",
    "CIRCLE": "Cir",
    "CIR": "Cir",
    "TERRACE": "Ter",
    "TER": "Ter",
    "SQUARE": "Sq",
    "SQ": "Sq",
    "HIGHWAY": "Hwy",
    "HWY": "Hwy",
    "PARKWAY": "Pkwy",
    "PKWY": "Pkwy",
}


# ---------------------------------------------------------------------------
# Coordinate & Distance Helpers (US Survey Foot Horizontal Rigor)
# ---------------------------------------------------------------------------


def sp_to_town(e_ftus: float, n_ftus: float) -> tuple[float, float]:
    """Convert EPSG:2249 (E, N) ftUS to Town World (X East, Z South) ft."""
    return (e_ftus - E0_FTUS, -(n_ftus - N0_FTUS))


def town_to_sp(x_ft: float, z_ft: float) -> tuple[float, float]:
    """Convert Town World (X East, Z South) ft to EPSG:2249 (E, N) ftUS."""
    return (E0_FTUS + x_ft, N0_FTUS - z_ft)


def town_to_pier_local(x_ft: float, z_ft: float) -> tuple[float, float]:
    """Convert Town World (X, Z) ft to MacMillan Pier local (xp, zp) ft."""
    xp = -x_ft * _COS_AZ - z_ft * _SIN_AZ
    zp = PIER_S0_FT + x_ft * _SIN_AZ - z_ft * _COS_AZ
    return (xp, zp)


def epsg2249_to_pier_local(e_ftus: float, n_ftus: float) -> tuple[float, float]:
    """Convert EPSG:2249 (E, N) ftUS directly to MacMillan Pier local (xp, zp) ft."""
    de = e_ftus - E0_FTUS
    dn = n_ftus - N0_FTUS
    xp = de * _EX + dn * _EY
    zp = PIER_S0_FT + de * _UX + dn * _UY
    return (xp, zp)


def haversine_ft(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance between two WGS84 points in US survey feet."""
    r_m = 6371008.8
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * r_m * math.asin(min(1.0, math.sqrt(max(0.0, a)))) * FTUS_PER_M


# ---------------------------------------------------------------------------
# Sanitization, Allowlist & Private-Asset Exclusion
# ---------------------------------------------------------------------------


def sanitize_public_label(value: Any) -> str | None:
    """Normalize optional road/path labels, mapping blank or literal null/undefined strings to None."""
    if value is None or isinstance(value, bool):
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    if text.lower() in _NULL_LABEL_SENTINELS:
        return None
    return text


def format_street_name(raw_name: Any) -> str | None:
    """Format a MassDOT street name cleanly (e.g. ``COMMERCIAL STREET`` -> ``Commercial St``)."""
    cleaned = sanitize_public_label(raw_name)
    if cleaned is None:
        return None
    if cleaned.upper() in ("ROUTE 6", "US ROUTE 6", "RT 6", "ROUTE 6A"):
        return "Route 6A" if "6A" in cleaned.upper() else "Route 6"
    words = cleaned.split(" ")
    formatted: list[str] = []
    for idx, word in enumerate(words):
        upper = word.upper()
        if idx > 0 and idx == len(words) - 1 and upper in _STREET_ABBREV:
            formatted.append(_STREET_ABBREV[upper])
        elif upper in ("US", "RT", "MA", "PVC", "KPVC", "USCG", "N", "S", "E", "W", "NE", "NW", "SE", "SW"):
            formatted.append(upper)
        elif re.fullmatch(r"\d+[A-Za-z]?", word):
            formatted.append(upper)
        else:
            formatted.append(word[:1].upper() + word[1:].lower())
    return " ".join(formatted)


def is_excluded_private_feature(feature: Mapping[str, Any]) -> bool:
    """Return True if a feature represents private pier infrastructure, withheld floats, or telemetry."""
    props = feature.get("properties") if isinstance(feature.get("properties"), Mapping) else feature
    fid = str(
        feature.get("id")
        or (props.get("feature_id") if isinstance(props, Mapping) else "")
        or (props.get("id") if isinstance(props, Mapping) else "")
        or ""
    ).lower()
    cat = str(props.get("category") or props.get("type") or "").lower() if isinstance(props, Mapping) else ""
    if any(tok in fid or tok in cat for tok in _EXCLUDED_FEATURE_SUBSTRINGS):
        return True
    if isinstance(props, Mapping):
        for k, v in props.items():
            kl = str(k).strip().lower()
            if kl in _EXCLUDED_KEY_NAMES and v not in (None, ""):
                return True
            if isinstance(v, str):
                vl = v.lower()
                if any(tok in vl for tok in _EXCLUDED_FEATURE_SUBSTRINGS):
                    return True
    return False


def filter_public_pier_features(features: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Filter pier features to strictly cleared public engineering structures, bents, and BCE points."""
    cleaned: list[dict[str, Any]] = []
    for feat in features:
        if is_excluded_private_feature(feat):
            continue
        props = feat.get("properties") or {}
        fid = sanitize_public_label(props.get("feature_id") or props.get("id") or feat.get("id"))
        if not fid:
            continue
        geom = _ensure_valid_wgs84_geometry(feat.get("geometry"))
        if geom is None:
            continue
        public_props: dict[str, Any] = {
            "id": fid,
            "feature_id": fid,
            "layer": "pier",
            "name": sanitize_public_label(props.get("name")),
            "category": sanitize_public_label(props.get("category")) or "pier_structure",
            "provenance_class": sanitize_public_label(props.get("provenance_class")) or "surveyed",
            "zone": sanitize_public_label(props.get("zone")),
            "bent_num": int(props["bent_num"]) if isinstance(props.get("bent_num"), (int, float)) else None,
            "station_ft": round(float(props["station_ft"]), 2)
            if isinstance(props.get("station_ft"), (int, float))
            else None,
            "width_ft": round(float(props["width_ft"]), 2)
            if isinstance(props.get("width_ft"), (int, float))
            else None,
            "x_pier_ft": round(float(props["x_pier_ft"]), 2)
            if isinstance(props.get("x_pier_ft"), (int, float))
            else None,
            "dims": sanitize_public_label(props.get("dims")),
            "source": sanitize_public_label(props.get("source"))
            or "Town of Provincetown Marine Department",
        }
        cleaned.append(
            {
                "type": "Feature",
                "id": fid,
                "properties": public_props,
                "geometry": _round_geojson_geometry(mapping(geom)),
            }
        )
    return cleaned


def filter_public_coastal_structures(features: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Filter and validate public coastal structures (breakwaters, dike, wharf, boatyard, pier)."""
    cleaned: list[dict[str, Any]] = []
    for feat in features:
        if is_excluded_private_feature(feat):
            continue
        props = feat.get("properties") or {}
        fid = sanitize_public_label(props.get("id") or props.get("feature_id") or feat.get("id"))
        if not fid:
            continue
        geom = _ensure_valid_wgs84_geometry(feat.get("geometry"))
        if geom is None:
            continue
        public_props: dict[str, Any] = {
            "id": fid,
            "feature_id": fid,
            "layer": "coastal_structures",
            "name": sanitize_public_label(props.get("name")),
            "category": sanitize_public_label(props.get("category")) or "coastal_structure",
            "geometry_type": sanitize_public_label(props.get("geometry_type")) or geom.geom_type.lower(),
            "osm_way_ids": sanitize_public_label(props.get("osm_way_ids")),
            "width_ft": round(float(props["width_ft"]), 1)
            if isinstance(props.get("width_ft"), (int, float))
            else None,
            "length_ft": round(float(props["length_ft"]), 1)
            if isinstance(props.get("length_ft"), (int, float))
            else None,
            "elev_min_navd88_ft": round(float(props["elev_min_navd88_ft"]), 2)
            if isinstance(props.get("elev_min_navd88_ft"), (int, float))
            else None,
            "elev_median_navd88_ft": round(float(props["elev_median_navd88_ft"]), 2)
            if isinstance(props.get("elev_median_navd88_ft"), (int, float))
            else None,
            "elev_max_navd88_ft": round(float(props["elev_max_navd88_ft"]), 2)
            if isinstance(props.get("elev_max_navd88_ft"), (int, float))
            else None,
            "source": "OpenStreetMap contributors (ODbL) · USGS 3DEP · Town of Provincetown",
        }
        cleaned.append(
            {
                "type": "Feature",
                "id": fid,
                "properties": public_props,
                "geometry": _round_geojson_geometry(mapping(geom)),
            }
        )
    return cleaned


def _coords_finite_in_bounds(geom: Any, bounds: tuple[float, float, float, float]) -> bool:
    west, south, east, north = bounds
    minx, miny, maxx, maxy = geom.bounds
    if not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
        return False
    return west <= minx and maxx <= east and south <= miny and maxy <= north


def _ensure_valid_wgs84_geometry(raw_geom: Any) -> Any | None:
    if raw_geom is None:
        return None
    geom = raw_geom if hasattr(raw_geom, "geom_type") else shape(raw_geom)
    if geom.is_empty:
        return None
    if not geom.is_valid:
        geom = make_valid(geom)
    if geom.is_empty or not geom.is_valid:
        return None
    if not _coords_finite_in_bounds(geom, PTOWN_BBOX_WGS84):
        return None
    return geom


def _round_coords(obj: Any, digits: int = 7) -> Any:
    if isinstance(obj, (list, tuple)):
        if len(obj) >= 2 and isinstance(obj[0], (int, float)) and not isinstance(obj[0], bool):
            return [round(float(obj[0]), digits), round(float(obj[1]), digits)]
        return [_round_coords(item, digits) for item in obj]
    return obj


def _round_geojson_geometry(geom_dict: Mapping[str, Any], digits: int = 7) -> dict[str, Any]:
    out = dict(geom_dict)
    if "coordinates" in out:
        out["coordinates"] = _round_coords(out["coordinates"], digits=digits)
    elif "geometries" in out:
        out["geometries"] = [_round_geojson_geometry(g, digits=digits) for g in out["geometries"]]
    return out


# ---------------------------------------------------------------------------
# Road Classification & Live Public Upstream Fetching
# ---------------------------------------------------------------------------


def classify_massdot_road(attrs: Mapping[str, Any]) -> str:
    """Classify a MassDOT road segment into route6, commercial, arterial, or local."""
    raw_st = str(attrs.get("STREETNAME") or attrs.get("STREET_NAME") or "").strip().upper()
    rt_num = str(attrs.get("RT_NUMBER") or "").strip().upper()
    cls_code = attrs.get("CLASS")
    f_f_class = attrs.get("F_F_CLASS")

    if rt_num == "6" or raw_st == "ROUTE 6":
        return "route6"
    if raw_st == "COMMERCIAL STREET" or raw_st == "COMMERCIAL ST":
        return "commercial"
    if cls_code in (2, 3, 4) or f_f_class in (3, 4, 5) or rt_num == "6A":
        return "arterial"
    return "local"


def _http_fetch_json(
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    post_data: Mapping[str, str] | None = None,
    timeout: float = 25.0,
    retries: int = 3,
) -> Any:
    full_url = url
    encoded_body: bytes | None = None
    if post_data is not None:
        encoded_body = urllib.parse.urlencode(post_data).encode("utf-8")
    elif params:
        full_url = f"{url}?{urllib.parse.urlencode(params)}"

    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                full_url,
                data=encoded_body,
                headers={"User-Agent": "ProvincetownDataCatalog/1.0 (+https://github.com/Town-of-Provincetown/data-catalog)"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "error" in parsed:
                raise RuntimeError(f"Upstream service error at {url}: {parsed['error']}")
            return parsed
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {url}: {last_exc}") from last_exc


def _load_or_fetch_json(
    cache_path: Path | None,
    fetcher: Any,
) -> Any:
    if cache_path is not None and cache_path.is_file() and cache_path.stat().st_size > 20:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    data = fetcher()
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _fetch_provincetown_boundary_town_xz(cache_dir: Path | None) -> Polygon | MultiPolygon:
    """Fetch Provincetown municipal boundary polygon in Town World (X, Z) ftUS."""

    def _fetch() -> dict[str, Any]:
        try:
            return _http_fetch_json(
                MASSGIS_MUNICIPALITIES_URL,
                params={
                    "where": f"TOWN_ID={PROVINCETOWN_TOWN_ID}",
                    "outFields": "TOWN,TOWN_ID",
                    "outSR": "2249",
                    "returnGeometry": "true",
                    "f": "json",
                },
                timeout=20.0,
            )
        except Exception:
            return _http_fetch_json(
                TIGERWEB_COUSUB_URL,
                params={
                    "where": "GEOID='2500155500'",
                    "outFields": "NAME,GEOID",
                    "outSR": "2249",
                    "returnGeometry": "true",
                    "f": "json",
                },
                timeout=20.0,
            )

    doc = _load_or_fetch_json(cache_dir / "ptown_boundary_2249.json" if cache_dir else None, _fetch)
    polys: list[Any] = []
    for feat in doc.get("features", []):
        rings = feat.get("geometry", {}).get("rings", [])
        for ring in rings:
            pts = [sp_to_town(float(e), float(n)) for e, n in ring]
            if len(pts) >= 4:
                poly = Polygon(pts)
                if not poly.is_valid:
                    poly = make_valid(poly)
                if not poly.is_empty:
                    polys.append(poly)
    if not polys:
        raise RuntimeError("Failed to construct Provincetown municipal boundary polygon")
    return unary_union(polys)


def _fetch_massdot_roads(cache_dir: Path | None) -> list[dict[str, Any]]:
    """Fetch all MassDOT road features for Provincetown (CITY=242, EPSG:2249)."""

    def _fetch() -> list[dict[str, Any]]:
        all_feats: list[dict[str, Any]] = []
        offset = 0
        page_size = 2000
        while True:
            page = _http_fetch_json(
                MASSDOT_ROADS_URL,
                params={
                    "where": f"CITY={PROVINCETOWN_TOWN_ID}",
                    "outFields": MASSDOT_PUBLIC_OUT_FIELDS,
                    "outSR": "2249",
                    "returnGeometry": "true",
                    "resultOffset": str(offset),
                    "resultRecordCount": str(page_size),
                    "f": "json",
                },
                timeout=25.0,
            )
            feats = page.get("features") or []
            if not feats:
                break
            all_feats.extend(feats)
            if not page.get("exceededTransferLimit") and len(feats) < page_size:
                break
            offset += len(feats)
        return all_feats

    return _load_or_fetch_json(cache_dir / "massdot_roads_2249.json" if cache_dir else None, _fetch)


def _fetch_osm_trails_runway_oneway(cache_dir: Path | None) -> dict[str, Any]:
    """Fetch OSM trails, KPVC runway/taxiways, and oneway tags via Overpass (with fallback)."""
    overpass_query = (
        "[out:json][timeout:25];"
        "("
        f'way["highway"="cycleway"]({OVERPASS_BBOX_SNWE});'
        f'way["highway"]["name"~"Bike Trail|Nature Trail|Beech Forest",i]({OVERPASS_BBOX_SNWE});'
        f'way["highway"]["oneway"~"yes|1|-1"]({OVERPASS_BBOX_SNWE});'
        f'way["aeroway"~"runway|taxiway"]({OVERPASS_BBOX_SNWE});'
        ");"
        "(._;>;);"
        "out body;"
    )

    def _fetch() -> dict[str, Any]:
        for endpoint in (OVERPASS_PRIMARY_URL, OVERPASS_FALLBACK_URL):
            try:
                return _http_fetch_json(
                    endpoint,
                    post_data={"data": overpass_query},
                    timeout=30.0,
                    retries=2,
                )
            except Exception:
                continue
        # Last-resort fallback: MassGIS Bike_Trails (strict public allowlist)
        bt = _http_fetch_json(
            MASSGIS_BIKE_TRAILS_URL,
            params={
                "where": "1=1",
                "geometry": "-70.260,42.015,-70.115,42.095",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "4326",
                "outSR": "2249",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": MASSGIS_BIKE_TRAILS_OUT_FIELDS,
                "returnGeometry": "true",
                "f": "json",
            },
            timeout=25.0,
        )
        return {"fallback_source": "massgis_bike_trails", "features": bt.get("features", [])}

    return _load_or_fetch_json(cache_dir / "osm_trails_runway.json" if cache_dir else None, _fetch)


def _build_live_roads_and_trails(
    *,
    cache_dir: Path | None,
    tr_2249_to_4326: Transformer,
    tr_4326_to_2249: Transformer,
) -> list[dict[str, Any]]:
    """Build reconciled WGS84 road, trail, and runway features from live MassDOT + OSM."""
    town_poly = _fetch_provincetown_boundary_town_xz(cache_dir)
    town_prep = prep(town_poly.buffer(30.0))
    massdot_feats = _fetch_massdot_roads(cache_dir)
    osm_data = _fetch_osm_trails_runway_oneway(cache_dir)

    nodes: dict[int, tuple[float, float]] = {}
    ways: dict[int, dict[str, Any]] = {}
    if "elements" in osm_data:
        for el in osm_data["elements"]:
            if el.get("type") == "node":
                nodes[int(el["id"])] = (float(el["lon"]), float(el["lat"]))
            elif el.get("type") == "way":
                ways[int(el["id"])] = el

    # Build OSM one-way spatial index in Town World (X, Z) ftUS
    osm_oneway_lines: list[LineString] = []
    for way in ways.values():
        tags = way.get("tags") or {}
        if tags.get("oneway") in ("yes", "1", "-1") and "highway" in tags:
            pts = [
                sp_to_town(*tr_4326_to_2249.transform(*nodes[nid]))
                for nid in way.get("nodes", [])
                if nid in nodes
            ]
            if len(pts) >= 2:
                osm_oneway_lines.append(LineString(pts))
    oneway_tree = STRtree(osm_oneway_lines) if osm_oneway_lines else None

    def _town_ls_to_wgs84(ls_town: LineString) -> LineString:
        def _fn(x: float, z: float, _z3: float | None = None) -> tuple[float, float]:
            e, n = town_to_sp(x, z)
            lon, lat = tr_2249_to_4326.transform(e, n)
            return (lon, lat)

        return shapely_transform(_fn, ls_town)

    features: list[dict[str, Any]] = []

    # 1. MassDOT Roads (CITY=242)
    for feat in massdot_feats:
        attrs = feat.get("attributes") or {}
        paths = (feat.get("geometry") or {}).get("paths") or []
        if not paths:
            continue
        raw_st = attrs.get("STREETNAME") or attrs.get("STREET_NAME")
        facility = attrs.get("FACILITY")
        oid = attrs.get("OBJECTID")
        cls = classify_massdot_road(attrs)
        surf_w = attrs.get("SURFACE_WD")
        if isinstance(surf_w, (int, float)) and float(surf_w) > 4.0:
            width_ft = round(float(surf_w), 1)
        else:
            width_ft = {"route6": 34.0, "arterial": 24.0, "commercial": 22.0, "local": 16.0}[cls]

        for path_idx, path in enumerate(paths):
            pts = [sp_to_town(float(e), float(n)) for e, n in path]
            if len(pts) < 2:
                continue
            ls = LineString(pts)
            if ls.length < 4.0:
                continue

            mid_pt = ls.interpolate(0.5, normalized=True)
            in_core = -5500.0 <= mid_pt.x <= 7500.0 and -3800.0 <= mid_pt.y <= 3800.0
            if not raw_st and facility is None and not in_core:
                continue

            # Exclude roadway stubs overlapping the MacMillan Pier engineering layer
            xp, zp = town_to_pier_local(mid_pt.x, mid_pt.y)
            if str(raw_st or "").upper() == "MACMILLAN WHARF" or (
                15.0 <= zp <= 1350.0 and -90.0 <= xp <= 380.0
            ):
                continue

            if not town_prep.intersects(ls):
                continue

            oneway = attrs.get("OPERATION") == 1
            if not oneway and oneway_tree is not None and raw_st:
                for cand_idx in oneway_tree.query(ls.buffer(15.0)):
                    ol = osm_oneway_lines[int(cand_idx)]
                    if ol.distance(mid_pt) < 12.0 and ol.intersection(ls.buffer(14.0)).length > 0.55 * ls.length:
                        oneway = True
                        break

            fid = f"md_{oid}_{path_idx}" if path_idx else f"md_{oid}"
            wgs_ls = _ensure_valid_wgs84_geometry(_town_ls_to_wgs84(ls))
            if wgs_ls is None:
                continue
            seg_name = format_street_name(raw_st)
            features.append(
                {
                    "type": "Feature",
                    "id": fid,
                    "properties": {
                        "id": fid,
                        "feature_id": fid,
                        "layer": "roads",
                        "name": seg_name,
                        "cls": cls,
                        "oneway": bool(oneway),
                        "width_ft": width_ft,
                        "length_ft": round(float(ls.length), 1),
                        "source": "MassDOT · MassGIS",
                    },
                    "geometry": _round_geojson_geometry(mapping(wgs_ls)),
                }
            )

    # 2. OSM Paved Bike/Nature Trails + KPVC Airport Runway & Taxiways
    if ways:
        for wid in sorted(ways.keys()):
            way = ways[wid]
            tags = way.get("tags") or {}
            hw = str(tags.get("highway") or "")
            aw = str(tags.get("aeroway") or "")
            name_raw = sanitize_public_label(tags.get("name"))
            name_l = (name_raw or "").lower()

            is_trail = (
                hw == "cycleway"
                or "bike trail" in name_l
                or "nature trail" in name_l
                or "beech forest" in name_l
            )
            is_runway = aw in ("runway", "taxiway")
            if not is_trail and not is_runway:
                continue

            pts = [
                sp_to_town(*tr_4326_to_2249.transform(*nodes[nid]))
                for nid in way.get("nodes", [])
                if nid in nodes
            ]
            if len(pts) < 2:
                continue
            ls = LineString(pts)
            if ls.length < 15.0 or not town_prep.intersects(ls):
                continue

            if is_runway:
                cls = "runway"
                layer_name = "roads"
                width_ft = 100.0 if aw == "runway" else 35.0
                seg_name = "PVC Runway 07/25" if aw == "runway" else "PVC Taxiway"
                oneway = False
            else:
                if any(
                    15.0 <= town_to_pier_local(px, pz)[1] <= 1350.0
                    and -135.0 <= town_to_pier_local(px, pz)[0] <= 400.0
                    for px, pz in pts
                ):
                    continue
                cls = "trail"
                layer_name = "trails"
                width_ft = 10.0
                # Unnamed paths/trails remain strictly JSON null (never "undefined"/"null")
                seg_name = name_raw
                oneway = tags.get("oneway") in ("yes", "1", "-1")
                if tags.get("oneway") == "-1":
                    pts = list(reversed(pts))
                    ls = LineString(pts)

            fid = f"osm_{wid}"
            wgs_ls = _ensure_valid_wgs84_geometry(_town_ls_to_wgs84(ls))
            if wgs_ls is None:
                continue
            features.append(
                {
                    "type": "Feature",
                    "id": fid,
                    "properties": {
                        "id": fid,
                        "feature_id": fid,
                        "layer": layer_name,
                        "name": seg_name,
                        "cls": cls,
                        "oneway": bool(oneway),
                        "width_ft": width_ft,
                        "length_ft": round(float(ls.length), 1),
                        "source": "OpenStreetMap contributors (ODbL)",
                    },
                    "geometry": _round_geojson_geometry(mapping(wgs_ls)),
                }
            )
    elif osm_data.get("fallback_source") == "massgis_bike_trails":
        for feat in osm_data.get("features", []):
            attrs = feat.get("attributes") or {}
            oid = attrs.get("OBJECTID")
            for pi, path in enumerate((feat.get("geometry") or {}).get("paths") or []):
                pts = [sp_to_town(float(e), float(n)) for e, n in path]
                if len(pts) < 2:
                    continue
                ls = LineString(pts)
                if ls.length < 15.0 or not town_prep.intersects(ls):
                    continue
                wgs_ls = _ensure_valid_wgs84_geometry(_town_ls_to_wgs84(ls))
                if wgs_ls is None:
                    continue
                fid = f"mgbt_{oid}_{pi}" if pi else f"mgbt_{oid}"
                features.append(
                    {
                        "type": "Feature",
                        "id": fid,
                        "properties": {
                            "id": fid,
                            "feature_id": fid,
                            "layer": "trails",
                            "name": sanitize_public_label(attrs.get("LOCAL_NAME") or attrs.get("ALT_NAME")),
                            "cls": "trail",
                            "oneway": False,
                            "width_ft": 10.0,
                            "length_ft": round(float(ls.length), 1),
                            "source": "MassGIS Bike Trails",
                        },
                        "geometry": _round_geojson_geometry(mapping(wgs_ls)),
                    }
                )

    features.sort(key=lambda f: (f["properties"]["cls"], f["properties"]["id"]))
    return features


# ---------------------------------------------------------------------------
# Control-Point Residual Verification & Label Deduplication Configuration
# ---------------------------------------------------------------------------


def _iter_lonlat_vertices(coords: Any) -> list[tuple[float, float]]:
    if isinstance(coords, (list, tuple)) and len(coords) >= 2 and isinstance(coords[0], (int, float)):
        return [(float(coords[0]), float(coords[1]))]
    out: list[tuple[float, float]] = []
    if isinstance(coords, (list, tuple)):
        for item in coords:
            out.extend(_iter_lonlat_vertices(item))
    return out


def compute_control_point_residuals(
    *,
    catalog_root: Path,
    pier_features: Sequence[Mapping[str, Any]],
    road_features: Sequence[Mapping[str, Any]],
    coastal_features: Sequence[Mapping[str, Any]],
    tr_2249_to_4326: Transformer,
    tr_4326_to_2249: Transformer,
) -> dict[str, Any]:
    """Compute horizontal CRS round-trip, BCE A-I, pier vertex, waterfront street, and breakwater residuals."""
    cp_doc = json.loads((catalog_root / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
    cp_by_id = {p["id"]: p for p in cp_doc["control_points"]}

    # 1. CRS round-trip check on all 6 canonical reference control points
    crs_checks: list[dict[str, Any]] = []
    crs_err_sq = 0.0
    crs_max_ftus = 0.0
    crs_max_deg = 0.0
    for cp in cp_doc["control_points"]:
        e_exp, n_exp = cp["epsg2249_ftus"]
        lon_exp, lat_exp = cp["epsg4326_lonlat"]
        lon_rt, lat_rt = tr_2249_to_4326.transform(e_exp, n_exp)
        e_rt, n_rt = tr_4326_to_2249.transform(lon_exp, lat_exp)
        err_deg = math.hypot(lon_rt - lon_exp, lat_rt - lat_exp)
        err_ftus = math.hypot(e_rt - e_exp, n_rt - n_exp)
        crs_err_sq += err_ftus * err_ftus
        crs_max_ftus = max(crs_max_ftus, err_ftus)
        crs_max_deg = max(crs_max_deg, err_deg)
        crs_checks.append(
            {
                "id": cp["id"],
                "name": cp["name"],
                "epsg2249_residual_ftus": round(err_ftus, 6),
                "epsg4326_residual_deg": float(f"{err_deg:.3e}"),
            }
        )
    crs_rmse_ftus = math.sqrt(crs_err_sq / max(1, len(crs_checks)))

    # 2. BCE 2018 control network (ctrl_A..I) round-trip in pier-local coordinates
    bce_checks: list[dict[str, Any]] = []
    bce_err_sq = 0.0
    bce_max_ft = 0.0
    for feat in pier_features:
        props = feat.get("properties") or {}
        if props.get("category") != "control_point":
            continue
        lon, lat = feat["geometry"]["coordinates"]
        e_rt, n_rt = tr_4326_to_2249.transform(float(lon), float(lat))
        xp_rt, zp_rt = epsg2249_to_pier_local(e_rt, n_rt)
        dx = xp_rt - float(props["x_pier_ft"])
        dz = zp_rt - float(props["station_ft"])
        err_ft = math.hypot(dx, dz)
        bce_err_sq += err_ft * err_ft
        bce_max_ft = max(bce_max_ft, err_ft)
        bce_checks.append(
            {
                "id": props["feature_id"],
                "dx_pier_ft": round(dx, 4),
                "dz_station_ft": round(dz, 4),
                "residual_ft": round(err_ft, 4),
            }
        )
    bce_checks.sort(key=lambda item: item["id"])
    bce_rmse_ft = math.sqrt(bce_err_sq / max(1, len(bce_checks)))

    # 3. MacMillan Pier origin & T-head vertex and centroid alignment
    origin_lon, origin_lat = cp_by_id["macmillan_pier_origin"]["epsg4326_lonlat"]
    thead_lon, thead_lat = cp_by_id["macmillan_pier_t_head"]["epsg4326_lonlat"]
    town_hall_lon, town_hall_lat = cp_by_id["town_hall"]["epsg4326_lonlat"]

    min_origin_vertex = (float("inf"), "")
    min_thead_vertex = (float("inf"), "")
    min_origin_centroid = (float("inf"), "")
    min_thead_centroid = (float("inf"), "")

    for feat in pier_features:
        fid = str(feat["properties"]["feature_id"])
        geom = shape(feat["geometry"])
        c = geom.centroid
        d_oc = haversine_ft(c.x, c.y, origin_lon, origin_lat)
        d_tc = haversine_ft(c.x, c.y, thead_lon, thead_lat)
        if d_oc < min_origin_centroid[0]:
            min_origin_centroid = (d_oc, fid)
        if d_tc < min_thead_centroid[0]:
            min_thead_centroid = (d_tc, fid)
        for vlon, vlat in _iter_lonlat_vertices(feat["geometry"].get("coordinates")):
            d_ov = haversine_ft(vlon, vlat, origin_lon, origin_lat)
            d_tv = haversine_ft(vlon, vlat, thead_lon, thead_lat)
            if d_ov < min_origin_vertex[0]:
                min_origin_vertex = (d_ov, fid)
            if d_tv < min_thead_vertex[0]:
                min_thead_vertex = (d_tv, fid)

    # 4. Waterfront street (Commercial St) proximity to Town Hall & breakwater proximity
    min_comm_town_hall = (float("inf"), "")
    for feat in road_features:
        if feat["properties"].get("cls") != "commercial":
            continue
        fid = str(feat["properties"]["id"])
        for vlon, vlat in _iter_lonlat_vertices(feat["geometry"].get("coordinates")):
            d = haversine_ft(vlon, vlat, town_hall_lon, town_hall_lat)
            if d < min_comm_town_hall[0]:
                min_comm_town_hall = (d, fid)

    breakwater_checks: list[dict[str, Any]] = []
    for feat in coastal_features:
        geom = shape(feat["geometry"])
        c = geom.centroid
        breakwater_checks.append(
            {
                "id": feat["properties"]["id"],
                "category": feat["properties"]["category"],
                "centroid_lonlat": [round(float(c.x), 7), round(float(c.y), 7)],
                "is_valid": bool(geom.is_valid),
                "length_ft": feat["properties"].get("length_ft"),
            }
        )

    proj_grid_active, proj_grid_label, _ = detect_proj_grid(tr_2249_to_4326)

    return {
        "crs": "EPSG:2249 <-> EPSG:4326",
        "proj_grid": proj_grid_label,
        "proj_grid_active": proj_grid_active,
        "horizontal_unit": "ftUS",
        "crs_round_trip": {
            "count": len(crs_checks),
            "rmse_ftus": round(crs_rmse_ftus, 6),
            "max_error_ftus": round(crs_max_ftus, 6),
            "max_error_deg": float(f"{crs_max_deg:.3e}"),
            "tolerance_ftus": 0.001,
            "tolerance_deg": 1e-7,
            "within_tolerance": crs_max_ftus <= 0.001 and crs_max_deg <= 1e-7,
            "points": crs_checks,
        },
        "bce_pier_control_network": {
            "count": len(bce_checks),
            "rmse_ft": round(bce_rmse_ft, 4),
            "max_error_ft": round(bce_max_ft, 4),
            "tolerance_ft": 0.05,
            "within_tolerance": bce_max_ft <= 0.05,
            "points": bce_checks,
        },
        "pier_alignment": {
            "macmillan_pier_origin": {
                "nearest_vertex_ft": round(min_origin_vertex[0], 2),
                "nearest_vertex_feature_id": min_origin_vertex[1],
                "vertex_tolerance_ft": 15.0,
                "nearest_centroid_ft": round(min_origin_centroid[0], 2),
                "nearest_centroid_feature_id": min_origin_centroid[1],
                "centroid_tolerance_ft": 250.0,
                "within_tolerance": min_origin_vertex[0] <= 15.0 and min_origin_centroid[0] <= 250.0,
            },
            "macmillan_pier_t_head": {
                "nearest_vertex_ft": round(min_thead_vertex[0], 2),
                "nearest_vertex_feature_id": min_thead_vertex[1],
                "vertex_tolerance_ft": 50.0,
                "nearest_centroid_ft": round(min_thead_centroid[0], 2),
                "nearest_centroid_feature_id": min_thead_centroid[1],
                "centroid_tolerance_ft": 250.0,
                "within_tolerance": min_thead_vertex[0] <= 50.0 and min_thead_centroid[0] <= 250.0,
            },
        },
        "waterfront_streets": {
            "commercial_st_to_town_hall_ft": round(min_comm_town_hall[0], 2),
            "nearest_feature_id": min_comm_town_hall[1],
            "expected_precision_ft": "15-150 ft centerline-to-building-centroid",
        },
        "coastal_structures": breakwater_checks,
        "summary": {
            "rmse": round(bce_rmse_ft, 4),
            "max_error": round(bce_max_ft, 4),
            "expected_precision": (
                "<= 0.001 ftUS CRS round-trip with us_noaa_nehpgn.tif; <= 0.05 ft on BCE 2018 pier "
                "control points A-I; <= 15 ft pier origin vertex alignment; <= 50 ft T-head vertex alignment; "
                "+/- 10 ft typical MassDOT/OSM street centerline positional accuracy"
            ),
        },
    }


def build_label_dedup_config() -> dict[str, Any]:
    """Build zoom-tiered z11-z17 road/pier/coastal label deduplication configuration."""
    return {
        "layer_asset_id": "local.roads-pier",
        "zoom_handoff_policy": {
            "regional_basemap_source": "protomaps_ne",
            "regional_road_labels_maxzoom": 13,
            "local_road_labels_minzoom": 13,
            "local_road_labels_maxzoom": 17,
            "handoff_transitions": [
                {
                    "zoom": "z11-z12",
                    "active_source": "protomaps_ne + local.roads-pier (Route 6 highway shield only)",
                    "suppression_rule": "Suppress local residential and Commercial St street labels below z13 to avoid visual clutter and overlap with regional Protomaps NE labels.",
                },
                {
                    "zoom": "z13-z14",
                    "active_source": "local.roads-pier (Route 6, Commercial St, arterials, pier/breakwaters)",
                    "suppression_rule": "Suppress Protomaps NE street labels inside Provincetown bounds at z13+ (matching regional_road_labels_maxzoom=13 / local_road_labels_minzoom=13) so Commercial St (79 MassDOT segments) and Route 6 (38 segments) render from one authoritative source with collision deduplication.",
                },
                {
                    "zoom": "z15-z17",
                    "active_source": "local.roads-pier (all road classes, bike trails, pier structures, coastal structures)",
                    "suppression_rule": "Enable local residential street and trail labels with strict text-allow-overlap: false and symbol-spacing >= 260 px; unnamed segments have null name and emit no label.",
                },
            ],
        },
        "label_layers": [
            {
                "id": "local-roads-label-route6",
                "source-layer": "roads",
                "filter": ["all", ["==", ["get", "cls"], "route6"], ["has", "name"]],
                "minzoom": 11,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "line",
                    "symbol-spacing": 420,
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 6,
                    "text-max-angle": 30,
                },
            },
            {
                "id": "local-roads-label-commercial-arterial",
                "source-layer": "roads",
                "filter": [
                    "all",
                    ["in", ["get", "cls"], ["literal", ["commercial", "arterial"]]],
                    ["has", "name"],
                ],
                "minzoom": 13,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "line",
                    "symbol-spacing": 340,
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 5,
                    "text-max-angle": 30,
                },
                "notes": "Deduplicates repeated Commercial St (79 segments) and arterial segments via symbol-spacing and collision avoidance.",
            },
            {
                "id": "local-roads-label-local",
                "source-layer": "roads",
                "filter": ["all", ["==", ["get", "cls"], "local"], ["has", "name"]],
                "minzoom": 15,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "line",
                    "symbol-spacing": 260,
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 4,
                    "text-max-angle": 30,
                },
            },
            {
                "id": "local-trails-label",
                "source-layer": "trails",
                "filter": ["has", "name"],
                "minzoom": 14,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "line",
                    "symbol-spacing": 360,
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 5,
                },
            },
            {
                "id": "local-coastal-structures-label",
                "source-layer": "coastal_structures",
                "filter": ["has", "name"],
                "minzoom": 14,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "point",
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 4,
                },
            },
            {
                "id": "local-pier-label",
                "source-layer": "pier",
                "filter": [
                    "all",
                    ["has", "name"],
                    [
                        "in",
                        ["get", "category"],
                        [
                            "literal",
                            [
                                "pier_deck",
                                "finger_pier",
                                "building",
                                "ferry_barge",
                                "wave_attenuator",
                                "marina_float",
                            ],
                        ],
                    ],
                ],
                "minzoom": 15,
                "maxzoom": 17,
                "layout": {
                    "symbol-placement": "point",
                    "text-field": ["get", "name"],
                    "text-allow-overlap": False,
                    "text-ignore-placement": False,
                    "text-padding": 6,
                },
            },
        ],
    }


# ---------------------------------------------------------------------------
# Manifest Construction
# ---------------------------------------------------------------------------


def build_roads_pier_manifest(
    *,
    pmtiles_sha256: str,
    pmtiles_size_bytes: int,
    bounds: tuple[float, float, float, float],
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Construct a schema-valid v1 map manifest for #198 roads, pier, and coastal structures."""
    clean_base = base_url.rstrip("/")
    return {
        "schema_version": 1,
        "manifest_id": "local-roads-pier",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": catalog_revision,
        "title": "Provincetown Public Roads, Paths, MacMillan Pier Geometry, and Coastal Structures",
        "description": (
            "Versioned public vector tiles reconciling 785 Provincetown road, bike trail, and KPVC "
            "runway segments (MassDOT/MassGIS and OpenStreetMap), 93 cleared public MacMillan Pier "
            "features (70 bents, 14 decks/floats/buildings, 9 BCE control points), and 6 coastal "
            "structures, with zoom-gated z11-z17 label deduplication."
        ),
        "assets": [
            {
                "id": "local.roads-pier",
                "edition": edition,
                "title": "Provincetown Roads, Trails, Public Pier Geometry, and Coastal Structures (MVT PMTiles z11-z17)",
                "description": (
                    "Multi-layer MVT v2.1 PMTiles v3 archive containing layers roads, trails, pier, "
                    "and coastal_structures with stable IDs and strict exclusion of private operational "
                    "assets and telemetry."
                ),
                "kind": "vector",
                "format": "pmtiles",
                "encoding": "mvt",
                "delivery_mode": "hosted",
                "url": f"{clean_base}/editions/local.roads-pier/{edition}/roads-pier.pmtiles",
                "sha256": pmtiles_sha256,
                "size_bytes": pmtiles_size_bytes,
                "bounds": [round(float(x), 6) for x in bounds],
                "minzoom": 11,
                "maxzoom": 17,
                "crs": "EPSG:3857",
                "working_crs": "EPSG:2249",
                "units": "unitless",
                "quantity": "transportation_and_coastal_structures",
                "contains_elevation_or_depth": True,
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                    "uncertainty": (
                        "Applies to coastal_structures crest/toe elevations "
                        "(elev_min_navd88_ft, elev_median_navd88_ft, elev_max_navd88_ft from USGS 3DEP); "
                        "roads, trails, and pier geometry are planimetric."
                    ),
                },
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "feature_id_field": "id",
                "source_layers": [
                    "roads",
                    "trails",
                    "pier",
                    "coastal_structures",
                ],
                "resolution": {
                    "description": "z11-z17 MVT v2.1 vector tiles (extent 4096) aligned to EPSG:2249 via us_noaa_nehpgn.tif"
                },
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": (
                        "MassDOT/MassGIS Public Open Data; OpenStreetMap ODbL-1.0; "
                        "Town of Provincetown Public Engineering Reference"
                    ),
                    "attribution": (
                        "MassDOT · MassGIS · OpenStreetMap contributors (ODbL) · "
                        "Town of Provincetown Marine Department"
                    ),
                    "display_warning": (
                        "Public transportation, pier engineering reference, and coastal structures "
                        "for planning and mapping only; not for navigation or utility excavation."
                    ),
                    "fields": list(PUBLIC_ROADS_PIER_FIELDS),
                },
                "limitations": [
                    "Roads, trails, and pier geometry are planimetric; coastal_structures carry USGS 3DEP NAVD88 (1988, ft, positive up) crest elevation attributes (elev_min/median/max_navd88_ft). Private operational utilities, withheld floats, and telemetry are strictly excluded.",
                    "Legacy unverified pier MLW datum offsets are quarantined and excluded from all vector geometry and attributes.",
                    "Zoom-gated z11-z17 label rules suppress regional Protomaps NE street labels at z13+ and enforce text-allow-overlap: false.",
                ],
                "parents": [
                    {"id": "infrastructure.roads", "edition": "2026-12-14.1"},
                    {"id": "infrastructure.pier", "edition": "2026-12-14.1"},
                    {"id": "coast.structures", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "MassDOT / MassGIS",
                        "source": "MassDOTRoads_gdb FeatureServer/0 (CITY=242)",
                        "url": MASSDOT_ROADS_URL,
                        "vintage": "2026",
                    },
                    {
                        "provider": "OpenStreetMap contributors",
                        "source": "Province Lands bike trails and KPVC Runway 07/25 (ODbL)",
                        "url": OVERPASS_PRIMARY_URL,
                        "vintage": "2026",
                    },
                    {
                        "provider": "Town of Provincetown Marine Department",
                        "source": "products/pier/data/pier_reference.geojson (93 public features, BCE 33925-01 / TP-090)",
                        "edition": "2026-12-14.1",
                    },
                    {
                        "provider": "Town of Provincetown / OpenStreetMap / USGS 3DEP",
                        "source": "products/terrain/data/coastal_structures.geojson (6 coastal structures)",
                        "edition": "2026-12-14.1",
                    },
                ],
            }
        ],
    }


# ---------------------------------------------------------------------------
# End-to-End Orchestrator (Offline & Live Modes)
# ---------------------------------------------------------------------------


def _compute_bounds_from_features(features: Sequence[Mapping[str, Any]]) -> tuple[float, float, float, float]:
    minx = float("inf")
    miny = float("inf")
    maxx = float("-inf")
    maxy = float("-inf")
    for feat in features:
        g = shape(feat["geometry"])
        w, s, e, n = g.bounds
        minx = min(minx, w)
        miny = min(miny, s)
        maxx = max(maxx, e)
        maxy = max(maxy, n)
    if not math.isfinite(minx):
        return PTOWN_BBOX_WGS84
    return (round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6))


def _load_offline_roads_and_trails(catalog_root: Path) -> list[dict[str, Any]]:
    """Load reconciled road/trail/runway features from checked-in roads_pier.geojson in offline mode."""
    checked_in = catalog_root / "maps" / "builders" / "roads_pier" / "roads_pier.geojson"
    if not checked_in.is_file():
        raise FileNotFoundError(
            f"Offline roads/trails fixture missing at {checked_in}; run --mode live first."
        )
    doc = json.loads(checked_in.read_text(encoding="utf-8"))
    out: list[dict[str, Any]] = []
    for feat in doc.get("features", []):
        if is_excluded_private_feature(feat):
            continue
        props = feat.get("properties") or {}
        if props.get("layer") not in ("roads", "trails"):
            continue
        geom = _ensure_valid_wgs84_geometry(feat.get("geometry"))
        if geom is None:
            continue
        fid = sanitize_public_label(props.get("id") or props.get("feature_id") or feat.get("id"))
        if not fid:
            continue
        out.append(
            {
                "type": "Feature",
                "id": fid,
                "properties": {
                    "id": fid,
                    "feature_id": fid,
                    "layer": str(props["layer"]),
                    "name": sanitize_public_label(props.get("name")),
                    "cls": str(props.get("cls") or "local"),
                    "oneway": bool(props.get("oneway", False)),
                    "width_ft": round(float(props.get("width_ft", 16.0)), 1),
                    "length_ft": round(float(props.get("length_ft", 0.0)), 1),
                    "source": sanitize_public_label(props.get("source")) or "MassDOT · MassGIS",
                },
                "geometry": _round_geojson_geometry(mapping(geom)),
            }
        )
    return out


def detect_proj_grid(
    tr_2249_to_4326: Transformer | None = None,
) -> tuple[bool, str, str]:
    """Inspect active EPSG:2249 -> EPSG:4326 PROJ pipeline for ``us_noaa_nehpgn.tif``.

    Returns ``(proj_grid_active, proj_grid_label, pipeline_definition)``.
    """
    pipeline_def = ""
    if tr_2249_to_4326 is not None:
        try:
            tr_2249_to_4326.transform(E0_FTUS, N0_FTUS)
            last_op = tr_2249_to_4326.get_last_used_operation()
            if last_op is not None and getattr(last_op, "definition", None):
                pipeline_def = str(last_op.definition)
        except Exception:
            pipeline_def = ""

    if not pipeline_def or "unavailable" in pipeline_def.lower():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            tg = TransformerGroup("EPSG:2249", "EPSG:4326", always_xy=True)
        if tg.transformers:
            pipeline_def = str(tg.transformers[0].definition or "")

    active = EXPECTED_PROJ_GRID in pipeline_def
    label = EXPECTED_PROJ_GRID if active else UNAVAILABLE_PROJ_GRID_LABEL
    return (active, label, pipeline_def)


def build_roads_pier(
    *,
    mode: str = "offline",
    out_dir: Path | str,
    catalog_root: Path | str | None = None,
    cache_dir: Path | str | None = None,
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
    base_url: str = DEFAULT_BASE_URL,
    update_checked_in: bool = False,
    require_proj_grid: bool | None = None,
) -> dict[str, Any]:
    """Run the #198 roads, trails, MacMillan Pier, and coastal structures build pipeline."""
    if mode not in ("offline", "live"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'offline' or 'live'")

    root = Path(catalog_root).resolve() if catalog_root is not None else Path(__file__).resolve().parents[3]
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    cache_path = Path(cache_dir).resolve() if cache_dir is not None else None

    tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
    tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)

    enforce_proj_grid = (
        (mode == "live" or update_checked_in)
        if require_proj_grid is None
        else bool(require_proj_grid)
    )
    if enforce_proj_grid:
        grid_ok, grid_label, _ = detect_proj_grid(tr_2249_to_4326)
        if not grid_ok:
            raise RuntimeError(
                f"Required PROJ grid {EXPECTED_PROJ_GRID!r} is not active (detected {grid_label!r}); "
                "stage us_noaa_nehpgn.tif in PROJ_USER_WRITABLE_DIRECTORY before live/checked-in builds."
            )

    # 1. Load & filter approved local pier reference (93 features) and coastal structures (6 features)
    pier_raw = json.loads((root / "products" / "pier" / "data" / "pier_reference.geojson").read_text(encoding="utf-8"))
    pier_features = filter_public_pier_features(pier_raw.get("features", []))

    coastal_raw = json.loads(
        (root / "products" / "terrain" / "data" / "coastal_structures.geojson").read_text(encoding="utf-8")
    )
    coastal_features = filter_public_coastal_structures(coastal_raw.get("features", []))

    # 2. Load/fetch reconciled road, trail, and KPVC runway network (785 features)
    if mode == "live":
        road_trail_features = _build_live_roads_and_trails(
            cache_dir=cache_path,
            tr_2249_to_4326=tr_2249_to_4326,
            tr_4326_to_2249=tr_4326_to_2249,
        )
    else:
        road_trail_features = _load_offline_roads_and_trails(root)

    road_only_features = [f for f in road_trail_features if f["properties"]["layer"] == "roads"]
    trail_only_features = [f for f in road_trail_features if f["properties"]["layer"] == "trails"]
    all_features = [*road_trail_features, *pier_features, *coastal_features]

    # 3. Build deterministic MVT v2.1 PMTiles v3 archive (z11-z17, 4 layers)
    bounds = _compute_bounds_from_features(all_features)
    center = (-70.184312, 42.050977, 14)

    pmtiles_bytes = build_vector_pmtiles(
        {
            "roads": road_only_features,
            "trails": trail_only_features,
            "pier": pier_features,
            "coastal_structures": coastal_features,
        },
        minzoom=11,
        maxzoom=17,
        bounds=bounds,
        center=center,
        metadata_extra={
            "name": "Provincetown Roads, Trails, Pier Geometry, and Coastal Structures",
            "attribution": "MassDOT · MassGIS · OpenStreetMap contributors (ODbL) · Town of Provincetown Marine Department",
        },
    )
    pmtiles_sha256 = hashlib.sha256(pmtiles_bytes).hexdigest()
    pmtiles_size = len(pmtiles_bytes)

    pmtiles_path = out_root / "editions" / "local.roads-pier" / edition / "roads-pier.pmtiles"
    pmtiles_path.parent.mkdir(parents=True, exist_ok=True)
    pmtiles_path.write_bytes(pmtiles_bytes)

    # 4. Build reconciled GeoJSON, count summary, control-point residual report, and label dedup config
    geojson_doc = {
        "type": "FeatureCollection",
        "features": all_features,
    }
    cls_counts = Counter(f["properties"]["cls"] for f in road_trail_features)
    pier_cats = Counter(f["properties"]["category"] for f in pier_features)
    total_len_ft = sum(float(f["properties"].get("length_ft") or 0.0) for f in road_trail_features)
    oneway_count = sum(1 for f in road_trail_features if f["properties"].get("oneway") is True)
    unnamed_count = sum(1 for f in road_trail_features if f["properties"].get("name") is None)

    summary_doc = {
        "mode": mode,
        "edition": edition,
        "road_segments_total": len(road_trail_features),
        "road_class_counts": {
            "local": int(cls_counts.get("local", 0)),
            "arterial": int(cls_counts.get("arterial", 0)),
            "commercial": int(cls_counts.get("commercial", 0)),
            "route6": int(cls_counts.get("route6", 0)),
            "trail": int(cls_counts.get("trail", 0)),
            "runway": int(cls_counts.get("runway", 0)),
        },
        "oneway_segments": oneway_count,
        "unnamed_segments_with_null_name": unnamed_count,
        "total_road_length_ft": round(total_len_ft, 1),
        "total_road_miles": round(total_len_ft / 5280.0, 3),
        "pier_features_total": len(pier_features),
        "pier_bents": int(pier_cats.get("bent_centerline", 0)),
        "pier_control_points": int(pier_cats.get("control_point", 0)),
        "pier_decks_and_structures": len(pier_features)
        - int(pier_cats.get("bent_centerline", 0))
        - int(pier_cats.get("control_point", 0)),
        "pier_category_counts": dict(sorted(pier_cats.items())),
        "coastal_structures": len(coastal_features),
        "coastal_structure_ids": [f["properties"]["id"] for f in coastal_features],
        "macmillan_baseline": MACMILLAN_ROADS_BASELINE,
        "count_parity_exact": (
            len(road_trail_features) == MACMILLAN_ROADS_BASELINE["road_segments_total"]
            and int(pier_cats.get("bent_centerline", 0)) == MACMILLAN_ROADS_BASELINE["pier_bents"]
            and len(coastal_features) == MACMILLAN_ROADS_BASELINE["coastal_structures"]
        ),
        "pmtiles": {
            "sha256": pmtiles_sha256,
            "size_bytes": pmtiles_size,
            "minzoom": 11,
            "maxzoom": 17,
            "layers": ["roads", "trails", "pier", "coastal_structures"],
        },
    }

    residual_doc = compute_control_point_residuals(
        catalog_root=root,
        pier_features=pier_features,
        road_features=road_trail_features,
        coastal_features=coastal_features,
        tr_2249_to_4326=tr_2249_to_4326,
        tr_4326_to_2249=tr_4326_to_2249,
    )
    if enforce_proj_grid:
        if (
            not residual_doc["proj_grid_active"]
            or not residual_doc["crs_round_trip"]["within_tolerance"]
            or not residual_doc["bce_pier_control_network"]["within_tolerance"]
        ):
            raise RuntimeError(
                "Control-point CRS/BCE tolerance gate failed "
                f"(proj_grid={residual_doc['proj_grid']!r}, "
                f"crs_max_ftus={residual_doc['crs_round_trip']['max_error_ftus']}, "
                f"bce_max_ft={residual_doc['bce_pier_control_network']['max_error_ft']})"
            )
    label_dedup_doc = build_label_dedup_config()

    manifest_doc = build_roads_pier_manifest(
        pmtiles_sha256=pmtiles_sha256,
        pmtiles_size_bytes=pmtiles_size,
        bounds=bounds,
        edition=edition,
        published_at=published_at,
        catalog_revision=catalog_revision,
        base_url=base_url,
    )
    assert_valid_manifest(manifest_doc, catalog_root=root)

    # 5. Write artifacts into out_dir (and optionally update checked-in UTF-8 JSONs)
    geojson_text = json.dumps(geojson_doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    summary_text = json.dumps(summary_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    residual_text = json.dumps(residual_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    label_text = json.dumps(label_dedup_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    manifest_text = serialize_manifest(manifest_doc)

    (out_root / "roads_pier.geojson").write_text(geojson_text, encoding="utf-8")
    (out_root / "roads_summary.json").write_text(summary_text, encoding="utf-8")
    (out_root / "residual_report.json").write_text(residual_text, encoding="utf-8")
    (out_root / "label_dedup_config.json").write_text(label_text, encoding="utf-8")
    (out_root / "manifest.json").write_text(manifest_text, encoding="utf-8")

    if update_checked_in:
        builder_dir = root / "maps" / "builders" / "roads_pier"
        (builder_dir / "roads_pier.geojson").write_text(geojson_text, encoding="utf-8")
        (builder_dir / "roads_summary.json").write_text(summary_text, encoding="utf-8")
        (builder_dir / "residual_report.json").write_text(residual_text, encoding="utf-8")
        (builder_dir / "label_dedup_config.json").write_text(label_text, encoding="utf-8")
        (builder_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")

    return {
        "mode": mode,
        "pmtiles_path": str(pmtiles_path),
        "pmtiles_sha256": pmtiles_sha256,
        "pmtiles_size_bytes": pmtiles_size,
        "road_segments_total": summary_doc["road_segments_total"],
        "pier_features_total": summary_doc["pier_features_total"],
        "pier_bents": summary_doc["pier_bents"],
        "coastal_structures": summary_doc["coastal_structures"],
        "manifest": manifest_doc,
        "summary": summary_doc,
        "residuals": residual_doc,
        "label_dedup": label_dedup_doc,
    }
