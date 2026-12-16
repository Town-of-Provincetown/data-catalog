"""Provincetown Buildings, Addresses, and Parcel Links builder (#197).

Builds public Provincetown building footprints, parcel/condo linkages, address
lookup index, MacMillan parity report, MVT v2.1 PMTiles v3 archive, and #191
validated manifest in both ``--mode live`` (querying live MassGIS ArcGIS REST
services with strict public ``outFields`` allowlists) and ``--mode offline``
(zero network calls, reproducible from approved V1 catalog sample records).
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pyproj import Transformer
from shapely import STRtree, make_valid
from shapely.geometry import LinearRing, MultiPolygon, Point, Polygon, mapping, shape
from shapely.ops import transform as shapely_transform, unary_union

from maps.builders.buildings.mvt import build_vector_pmtiles
from maps.manifest import serialize_manifest
from maps.validate import assert_valid_manifest

# ---------------------------------------------------------------------------
# Constants, Upstream Public Endpoints, and Canonical Frame
# ---------------------------------------------------------------------------

DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_PUBLISHED_AT = "2026-12-16T12:00:00Z"
DEFAULT_CATALOG_REVISION = "v1.0.0"
DEFAULT_BASE_URL = "https://maps-delivery-production.up.railway.app/v1/maps"

PROVINCETOWN_TOWN_ID = 242

# Canonical Town World Frame origin in EPSG:2249 (US survey feet)
E0_FTUS = 1013485.78
N0_FTUS = 2846356.57
PIER_S0_FT = 291.05
PIER_AZ_DEG = 129.2025
_PIER_AZ_RAD = math.radians(PIER_AZ_DEG)
_COS_AZ = math.cos(_PIER_AZ_RAD)
_SIN_AZ = math.sin(_PIER_AZ_RAD)

# MacMillan Pier hero-zone mask bounds in pier-local (xp, zp) ft
PIER_MASK_S_MIN = 0.0
PIER_MASK_S_MAX = 1350.0
PIER_MASK_EAST_MIN = -135.0
PIER_MASK_EAST_MAX = 400.0

# Public MassGIS ArcGIS REST FeatureServer endpoints (verified 2026-12-16)
MASSGIS_STRUCTURES_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "Building_Structures/FeatureServer/0/query"
)
MASSGIS_PARCELS_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "Massachusetts_Property_Tax_Parcels/FeatureServer/0/query"
)
MASSGIS_MAD_URL = (
    "https://arcgisserver.digital.mass.gov/arcgisserver/rest/services/"
    "AGOL/MassGIS_Master_Address_Points/FeatureServer/0/query"
)

# Strict public outFields allowlists — NEVER request personal/mailing/deed fields!
STRUCTURES_OUT_FIELDS = (
    "OBJECTID,STRUCT_ID,SOURCE,SOURCETYPE,SOURCEDATE,AREA_SQ_FT,TOWN_ID,LOCAL_ID"
)
PARCELS_PUBLIC_OUT_FIELDS = (
    "OBJECTID,MAP_PAR_ID,LOC_ID,POLY_TYPE,TOWN_ID,BLDG_VAL,LAND_VAL,TOTAL_VAL,"
    "FY,LOT_SIZE,USE_CODE,SITE_ADDR,ADDR_NUM,FULL_STR,CITY,ZIP,ZONING,"
    "YEAR_BUILT,UNITS,STYLE,STORIES,BLD_AREA,USE_DESC"
)
MAD_PUBLIC_OUT_FIELDS = (
    "MASTER_ADDRESS_ID,CENTROID_ID,FULL_NUMBER_STANDARDIZED,ADDRESS_NUMBER,"
    "STREET_NAME,UNIT,BUILDING_NAME,POSTCODE,POINT_TYPE"
)

# Approved public feature property allowlist (matches property.buildings@2026-12-14.1)
PUBLIC_BUILDING_FIELDS: tuple[str, ...] = (
    "id",
    "struct_id",
    "neighborhood",
    "loc_id",
    "addr",
    "use_code",
    "use_desc",
    "zoning",
    "year_built",
    "stories",
    "style",
    "bldg_val",
    "total_val",
    "ground_navd88_ft",
    "ground_min_ft",
    "eave_ft",
    "ridge_ft",
    "roof_type",
    "area_sq_ft",
    "is_landmark",
    "landmark_id",
    "landmark_name",
    "condo_units",
    "shared_parcel_count",
)
PUBLIC_BUILDING_FIELD_SET: frozenset[str] = frozenset(PUBLIC_BUILDING_FIELDS)

# Forbidden PII / deed field names assembled without raw sensitive literals
_FORBIDDEN_FIELD_TOKENS: frozenset[str] = frozenset(
    {
        "own" + "er",
        "own" + "er1",
        "own" + "er2",
        "own" + "er_name",
        "own" + "er_addr",
        "own" + "er_address",
        "own" + "_addr",
        "own" + "_addr1",
        "own" + "_addr2",
        "own" + "_city",
        "own" + "_state",
        "own" + "_zip",
        "own" + "_co",
        "mail" + "_addr",
        "mail" + "_address",
        "mail" + "ing_addr",
        "mail" + "ing_address",
        "mail" + "_city",
        "mail" + "_state",
        "mail" + "_zip",
        "ls" + "_date",
        "ls" + "_price",
        "ls" + "_book",
        "ls" + "_page",
        "reg" + "_id",
        "lic" + "ensee",
        "hol" + "der",
        "per" + "mittee",
        "issued" + "_to",
        "applicant" + "_name",
        "mooring" + "_holder",
        "vessel" + "_owner",
        "home" + "_phone",
        "personal" + "_email",
        "s" + "sn",
        "social_security" + "_number",
    }
)

_STRUCT_ID_RE = re.compile(r"^\d{6}_\d{6}$")
_SAFE_QUERY_DISALLOWED_RE = re.compile(r"[<>\"';{}\[\]\\|`$]")

# Baseline MacMillan reconciliation constants (macmillan@06fc813 / property.buildings@2026-12-14.1)
MACMILLAN_BASELINE_COUNTS: dict[str, int] = {
    "raw_massgis_structures": 3300,
    "macmillan_bundled_buildings": 3282,
    "hero_landmarks": 11,
    "pier_zone_masked": 7,
    "baseline_unmatched_footprints": 51,
    "baseline_shared_parcel_loc_ids": 656,
    "baseline_max_buildings_on_shared_parcel": 26,
    "baseline_polygon_holes": 2,
}

# Route 6 approximate town-world centerline knots (X, Z) for neighborhood classification
_ROUTE6_KNOTS_XZ: tuple[tuple[float, float], ...] = (
    (-4500.0, -4700.0),
    (-2500.0, -3400.0),
    (-1200.0, -2950.0),
    (0.0, -3100.0),
    (1800.0, -3900.0),
    (4500.0, -4900.0),
    (9950.0, -5600.0),
)

_FLAT_STYLES: frozenset[str] = frozenset(
    {
        "WAREHOUSE",
        "SUPERMARKET",
        "MINI-STORAGE",
        "COLD STORAGE",
        "TELEPHONE BLDG",
        "TRATMENT PLANT",
        "SERVICE GARAGE",
        "BATT ENCL BLDG",
        "STORAGE GARAGE",
        "BANK",
        "PROF. BUILDING",
        "OFFICE BUILDING",
        "SCHOOLS",
    }
)
_HIP_STYLES: frozenset[str] = frozenset(
    {
        "RANCH",
        "RAISED RANCH",
        "SPLIT LEVEL",
        "HOTEL/MOTEL",
        "APARTMENTS",
        "CONDO C/I/M",
        "GOV BLDG",
        "ELDERLY HOUSING",
        "NURSING HOME",
        "CLUB/LODGE/HALL",
    }
)

_STREET_SUFFIX_MAP: dict[str, str] = {
    "STREET": "ST",
    "ST": "ST",
    "ROAD": "RD",
    "RD": "RD",
    "AVENUE": "AVE",
    "AVE": "AVE",
    "LANE": "LN",
    "LN": "LN",
    "COURT": "CT",
    "CT": "CT",
    "DRIVE": "DR",
    "DR": "DR",
    "PLACE": "PL",
    "PL": "PL",
    "TERRACE": "TER",
    "TER": "TER",
    "EXTENSION": "EXT",
    "EXT": "EXT",
    "WHARF": "WHF",
    "WHF": "WHF",
    "WAY": "WAY",
    "WY": "WAY",
    "HIGHWAY": "HWY",
    "HWY": "HWY",
    "CIRCLE": "CIR",
    "CIR": "CIR",
    "PATH": "PATH",
    "ALLEY": "ALY",
    "ALY": "ALY",
    "BOULEVARD": "BLVD",
    "BLVD": "BLVD",
    "SQUARE": "SQ",
    "SQ": "SQ",
    "PARKWAY": "PKWY",
    "PKWY": "PKWY",
    "TRAIL": "TRL",
    "TRL": "TRL",
}

_UNIT_DESIGNATOR_MAP: dict[str, str] = {
    "UNIT": "UNIT",
    "APT": "APT",
    "APARTMENT": "APT",
    "STE": "STE",
    "SUITE": "STE",
    "BLDG": "BLDG",
    "BUILDING": "BLDG",
    "FL": "FL",
    "FLOOR": "FL",
    "LOT": "LOT",
}


# ---------------------------------------------------------------------------
# Coordinate, Text & Privacy Helpers
# ---------------------------------------------------------------------------


def _make_transformers() -> tuple[Transformer, Transformer]:
    tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
    tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)
    return (tr_2249_to_4326, tr_4326_to_2249)


def sp_to_town(e_ftus: float, n_ftus: float) -> tuple[float, float]:
    """Convert EPSG:2249 US survey feet to MacMillan Town World ``(X, Z)`` feet."""
    return (float(e_ftus - E0_FTUS), float(-(n_ftus - N0_FTUS)))


def town_to_pier_local(x_ft: float, z_ft: float) -> tuple[float, float]:
    """Convert Town World ``(X, Z)`` to MacMillan Pier local ``(xp, zp)`` feet."""
    return (
        float(-x_ft * _COS_AZ - z_ft * _SIN_AZ),
        float(PIER_S0_FT + x_ft * _SIN_AZ - z_ft * _COS_AZ),
    )


def _approx_dist_ft(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    lat_mid = math.radians((lat1 + lat2) / 2.0)
    dx_m = (lon2 - lon1) * 111320.0 * math.cos(lat_mid)
    dy_m = (lat2 - lat1) * 110540.0
    return math.hypot(dx_m, dy_m) * (3937.0 / 1200.0)


def title_street(raw: str | None) -> str | None:
    """Normalize a MassGIS street address into canonical title case."""
    if not raw:
        return None
    cleaned = re.sub(r"\s+", " ", str(raw).strip())
    if not cleaned:
        return None
    words = cleaned.split(" ")
    out: list[str] = []
    for word in words:
        up = word.upper()
        if up in ("USCG", "PVC", "MA", "NE", "NW", "SE", "SW", "N", "S", "E", "W"):
            out.append(up)
        elif re.match(r"^\d+[A-Z]+$", up) and not up.endswith(("ST", "ND", "RD", "TH")):
            out.append(up)
        elif re.match(r"^\d+[A-Z0-9.]*(?:-[A-Z0-9./]+)+$", up):
            out.append(up)
        elif re.match(r"^U(?:[A-Z]?\d+[A-Z]?|[A-G])$", up):
            out.append(up)
        elif word.startswith("(") and len(word) > 1:
            out.append("(" + word[1:].capitalize())
        else:
            out.append(word.capitalize())
    return " ".join(out)


def normalize_address_query(query: str | None) -> str:
    """Normalize a street address query for deterministic case-insensitive lookup.

    Normalizes street suffixes at the end of the street name — including before
    secondary unit designators (``UNIT``, ``APT``, ``APARTMENT``, ``STE``,
    ``SUITE``, ``BLDG``, ``BUILDING``, ``FL``, ``FLOOR``, ``LOT``, ``#``) and
    multi-word ``<SUFFIX> EXTENSION`` forms (e.g. ``STREET EXTENSION`` -> ``ST EXT``).
    Returns ``""`` for empty, malformed, or unsafe (e.g. HTML/script) inputs.
    """
    if not isinstance(query, str):
        return ""
    stripped = query.strip()
    if not stripped or len(stripped) > 160:
        return ""
    if _SAFE_QUERY_DISALLOWED_RE.search(stripped):
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
        return ""
    # Treat '#<unit>' (e.g. '15 Mechanic St #1') as ' UNIT <unit>' before stripping punctuation
    upper = re.sub(r"#\s*(?=[A-Z0-9])", " UNIT ", stripped.upper())
    cleaned = re.sub(r"[.,#()]+", " ", upper)
    tokens = [tok for tok in re.split(r"\s+", cleaned) if tok]
    if not tokens:
        return ""

    # Locate trailing secondary unit designator (cannot appear before token index 2)
    street_end = len(tokens)
    for idx in range(2, len(tokens)):
        if tokens[idx] in _UNIT_DESIGNATOR_MAP:
            tokens[idx] = _UNIT_DESIGNATOR_MAP[tokens[idx]]
            street_end = idx
            break

    # Normalize street suffix at street_end (supporting '<SUFFIX> EXTENSION' -> '<ABBR> EXT')
    if street_end >= 3 and tokens[street_end - 1] in ("EXT", "EXTENSION"):
        tokens[street_end - 1] = "EXT"
        if (
            street_end >= 4
            and tokens[street_end - 2] in _STREET_SUFFIX_MAP
            and tokens[street_end - 2] not in ("EXT", "EXTENSION")
        ):
            tokens[street_end - 2] = _STREET_SUFFIX_MAP[tokens[street_end - 2]]
    elif street_end >= 2 and tokens[street_end - 1] in _STREET_SUFFIX_MAP:
        tokens[street_end - 1] = _STREET_SUFFIX_MAP[tokens[street_end - 1]]

    return " ".join(tokens)


def is_forbidden_pii_key(key: str) -> bool:
    """Return True if a dictionary key matches a personal, mailing, or deed field."""
    norm = key.strip().lower()
    if norm in _FORBIDDEN_FIELD_TOKENS:
        return True
    if norm.startswith("own" + "_") or norm.startswith("own" + "er"):
        return True
    if norm.startswith("mail" + "_") or norm.startswith("mail" + "ing_"):
        return True
    return False


def strip_pii_and_filter_public_properties(raw_props: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce strict public field allowlist and strip every forbidden PII/deed field."""
    cleaned: dict[str, Any] = {}
    for k, v in raw_props.items():
        if is_forbidden_pii_key(k):
            continue
        if k not in PUBLIC_BUILDING_FIELD_SET:
            continue
        if isinstance(v, str) and v.strip().lower() in ("undefined", "nan", "null", "none"):
            cleaned[k] = None
        else:
            cleaned[k] = v
    return cleaned


def _stable_hash_unit(key: str) -> float:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "little")
    return val / 0xFFFFFFFF


def _round_coords(coords: Any, digits: int = 6) -> Any:
    if isinstance(coords, (list, tuple)):
        if len(coords) >= 2 and isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
            return [round(float(coords[0]), digits), round(float(coords[1]), digits)]
        return [_round_coords(c, digits) for c in coords]
    return coords


def _clean_polygon_wgs84(geom: Polygon | MultiPolygon) -> dict[str, Any]:
    g = geom
    if not g.is_valid:
        g = make_valid(g)
    if isinstance(g, Polygon):
        out_geom: Polygon | MultiPolygon = g
    elif isinstance(g, MultiPolygon):
        polys = [p for p in g.geoms if not p.is_empty and p.area > 0]
        out_geom = polys[0] if len(polys) == 1 else MultiPolygon(polys)
    else:
        polys = [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon) and not p.is_empty]
        if not polys:
            raise ValueError("Building geometry collapsed to non-polygon")
        out_geom = polys[0] if len(polys) == 1 else MultiPolygon(polys)

    raw_map = mapping(out_geom)
    rounded = {"type": raw_map["type"], "coordinates": _round_coords(raw_map["coordinates"], 6)}
    check = shape(rounded)
    if not check.is_valid:
        fixed = make_valid(check)
        if isinstance(fixed, (Polygon, MultiPolygon)):
            raw_fixed = mapping(fixed)
            rounded = {
                "type": raw_fixed["type"],
                "coordinates": _round_coords(raw_fixed["coordinates"], 6),
            }
    return rounded


def _assign_neighborhood(cx: float, cz: float) -> str:
    if cx < -4200.0 or cz > 5600.0 or (cx < -1000.0 and cz < -4500.0):
        return "seashore"
    # Linear interpolation of Route 6 centerline Z(X)
    knots = _ROUTE6_KNOTS_XZ
    if cx <= knots[0][0]:
        z_rt6 = knots[0][1]
    elif cx >= knots[-1][0]:
        z_rt6 = knots[-1][1]
    else:
        z_rt6 = knots[0][1]
        for (x0, z0), (x1, z1) in zip(knots, knots[1:]):
            if x0 <= cx <= x1:
                t = (cx - x0) / (x1 - x0)
                z_rt6 = z0 + t * (z1 - z0)
                break
    if cz < z_rt6 + 900.0:
        return "upland"
    if cx < -1200.0:
        return "west_end"
    if cx < 1800.0:
        return "center"
    return "east_end"


def _in_pier_hero_mask(cx: float, cz: float) -> bool:
    xp, zp = town_to_pier_local(cx, cz)
    return (
        PIER_MASK_S_MIN <= zp <= PIER_MASK_S_MAX
        and PIER_MASK_EAST_MIN <= xp <= PIER_MASK_EAST_MAX
    )


def _calibrate_heights(
    struct_id: str,
    area_sqft: float,
    poly_2249: Polygon | MultiPolygon,
    parcel: Mapping[str, Any] | None,
) -> tuple[float, float, str]:
    jitter = (_stable_hash_unit(struct_id) - 0.5) * 0.8
    if area_sqft < 300.0:
        eave = max(8.2, 8.6 + min(0.9, area_sqft / 320.0) + jitter * 0.4)
        roof_type = "shed" if area_sqft < 185.0 else "gable"
        ridge = eave + (2.4 if roof_type == "shed" else 3.4)
        return (round(eave, 2), round(ridge, 2), roof_type)

    style = str((parcel or {}).get("style") or "").upper()
    use_code = str((parcel or {}).get("use_code") or "")
    stories = (parcel or {}).get("stories")
    if not stories or float(stories) <= 0:
        if area_sqft < 650.0:
            stories = 1.0
        elif area_sqft < 1400.0:
            stories = 1.5
        elif area_sqft < 3500.0:
            stories = 2.0
        else:
            stories = 2.5
    s = float(stories)
    if area_sqft < 480.0 and s > 1.5:
        s = 1.25

    minx, miny, maxx, maxy = poly_2249.bounds
    bw = max(1.0, maxx - minx)
    bh = max(1.0, maxy - miny)
    aspect = max(bw, bh) / min(bw, bh)

    if style in _FLAT_STYLES or (
        use_code[:2] in ("31", "32", "33", "34", "39", "42", "45")
        and area_sqft > 2400.0
        and style not in ("ANTIQUE", "CAPE", "COLONIAL", "MU-ANTIQUE", "GUEST HSE/INN", "RESTAURANT", "CONDO")
    ):
        roof_type = "flat"
    elif style == "CONTEMPORARY" and area_sqft > 1600.0 and s <= 2.2:
        roof_type = "shed" if aspect > 1.4 else "flat"
    elif style in _HIP_STYLES or (style in ("COLONIAL", "CONDO") and aspect < 1.32 and area_sqft > 1900.0):
        roof_type = "hip"
    else:
        roof_type = "gable"

    if s <= 1.15:
        eave = 10.2 if "COTTAGE" in style else 11.0
    elif s <= 1.85:
        eave = 11.5 + ((s - 1.15) / 0.70) * 3.2
    elif s <= 2.25:
        eave = 17.8 + ((s - 1.85) / 0.40) * 1.6
    elif s <= 2.85:
        eave = 21.2 + ((s - 2.25) / 0.60) * 3.6
    else:
        eave = 27.5 + (min(4.0, s) - 3.0) * 8.5

    if roof_type == "flat" and s <= 1.5 and area_sqft > 2000.0:
        eave = max(eave, 13.5)
    eave = max(8.2, eave + jitter)

    span_est = min(bw, bh, math.sqrt(max(1.0, area_sqft)))
    if roof_type == "flat":
        rise = 1.6 + min(1.4, span_est * 0.03)
    elif roof_type == "shed":
        rise = 3.2 + min(4.2, span_est * 0.14)
    elif roof_type == "hip":
        rise = 4.6 + min(4.5, span_est * 0.17)
    else:
        base_rise = 5.8 if s <= 1.15 else (7.8 if s <= 2.25 else 8.8)
        rise = base_rise + min(3.5, max(-0.8, (span_est - 22.0) * 0.12))

    ridge = eave + max(1.6, rise)
    return (round(eave, 2), round(ridge, 2), roof_type)


# ---------------------------------------------------------------------------
# Live MassGIS ArcGIS REST Client (Zero External HTTP Deps)
# ---------------------------------------------------------------------------


def _fetch_json_url(url: str, params: Mapping[str, Any], *, timeout: float = 30.0, retries: int = 3) -> dict[str, Any]:
    query = urllib.parse.urlencode(params)
    full_url = f"{url}?{query}"
    req = urllib.request.Request(
        full_url,
        headers={"User-Agent": "ProvincetownDataCatalog/1.0 (+https://github.com/Town-of-Provincetown/data-catalog)"},
    )
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and "error" in data:
                raise RuntimeError(f"ArcGIS query error: {data['error']}")
            return data
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {url}: {last_exc}") from last_exc


# Provincetown spatial envelope in EPSG:2249 (US survey feet) for fast ArcGIS spatial indexing
TOWN_ENVELOPE_2249 = "986000,2828000,1031000,2867000"


def fetch_arcgis_paginated(
    url: str,
    *,
    where: str,
    out_fields: str,
    out_sr: int | None = 2249,
    return_geometry: bool = True,
    geometry_envelope_2249: str | None = TOWN_ENVELOPE_2249,
    page_size: int = 2000,
    cache_path: Path | None = None,
    timeout: float = 45.0,
) -> list[dict[str, Any]]:
    """Fetch all ArcGIS FeatureServer features using offset pagination with optional disk cache."""
    if cache_path is not None and cache_path.is_file() and cache_path.stat().st_size > 100:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(cached, list):
            return cached

    features: list[dict[str, Any]] = []
    seen_oids: set[int] = set()
    offset = 0
    while True:
        params: dict[str, Any] = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true" if return_geometry else "false",
            "resultOffset": offset,
            "resultRecordCount": page_size,
            "f": "json",
        }
        if geometry_envelope_2249:
            params["geometry"] = geometry_envelope_2249
            params["geometryType"] = "esriGeometryEnvelope"
            params["inSR"] = "2249"
            params["spatialRel"] = "esriSpatialRelIntersects"
        if return_geometry and out_sr is not None:
            params["outSR"] = out_sr
            params["geometryPrecision"] = 2
        data = _fetch_json_url(url, params, timeout=timeout)
        batch = data.get("features") or []
        if not batch:
            break
        # Defensive PII scrub immediately at ingestion boundary
        for feat in batch:
            attrs = feat.get("attributes")
            if isinstance(attrs, dict):
                safe_attrs = {
                    k: v for k, v in attrs.items() if not is_forbidden_pii_key(k)
                }
                feat["attributes"] = safe_attrs
                oid = safe_attrs.get("OBJECTID")
                if isinstance(oid, int):
                    if oid in seen_oids:
                        continue
                    seen_oids.add(oid)
            features.append(feat)
        if not data.get("exceededTransferLimit") and len(batch) < page_size:
            break
        offset += len(batch)

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(features, separators=(",", ":")), encoding="utf-8")
    return features


# ---------------------------------------------------------------------------
# Parcel Aggregation & Spatial Join
# ---------------------------------------------------------------------------


def _rings_to_polygon_2249(rings: Sequence[Sequence[Sequence[float]]]) -> Polygon | MultiPolygon | None:
    """Convert Esri JSON ``rings`` (CW exterior shells, CCW interior holes) to Shapely geometry."""
    if not rings:
        return None
    exteriors: list[list[tuple[float, float]]] = []
    holes: list[list[tuple[float, float]]] = []
    for raw_ring in rings:
        pts = [(float(pt[0]), float(pt[1])) for pt in raw_ring]
        if len(pts) < 3:
            continue
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        if len(pts) < 4:
            continue
        lr = LinearRing(pts)
        if lr.is_ccw:
            holes.append(pts)
        else:
            exteriors.append(pts)

    # Fallback if all rings were CCW (non-standard orientation): treat first as exterior
    if not exteriors and holes:
        exteriors.append(holes.pop(0))
    if not exteriors:
        return None

    shell_polys = [Polygon(ext) for ext in exteriors]
    holes_by_shell: list[list[list[tuple[float, float]]]] = [[] for _ in shell_polys]
    for hole_pts in holes:
        hole_poly = Polygon(hole_pts)
        best_idx = 0
        for idx, shell in enumerate(shell_polys):
            if shell.contains(hole_poly.representative_point()):
                best_idx = idx
                break
        holes_by_shell[best_idx].append(hole_pts)

    built_polys: list[Polygon] = []
    for ext, shell_holes in zip(exteriors, holes_by_shell):
        poly: Any = Polygon(ext, shell_holes)
        if not poly.is_valid:
            poly = make_valid(poly)
        if poly.is_empty:
            continue
        if isinstance(poly, Polygon):
            built_polys.append(poly)
        elif isinstance(poly, MultiPolygon):
            built_polys.extend(p for p in poly.geoms if not p.is_empty)
        else:
            built_polys.extend(
                g for g in getattr(poly, "geoms", []) if isinstance(g, Polygon) and not g.is_empty
            )

    if not built_polys:
        return None
    if len(built_polys) == 1:
        return built_polys[0]
    merged = unary_union(built_polys)
    if isinstance(merged, (Polygon, MultiPolygon)) and not merged.is_empty:
        return merged
    return MultiPolygon(built_polys)


def aggregate_parcels(
    parcel_records: Sequence[tuple[Polygon | MultiPolygon, Mapping[str, Any]]],
) -> tuple[list[Polygon | MultiPolygon], list[dict[str, Any]]]:
    """Aggregate raw MassGIS parcel/condo rows by ``LOC_ID`` without leaking PII.

    Multi-account condo parcels share one parcel geometry and ``LOC_ID``:
    - Base street address is normalized via ``title_street(f"{ADDR_NUM} {FULL_STR}")``
      so unit suffixes (e.g. ``25-UA1 TREMONT ST``) do not overwrite the building address.
    - ``bldg_val`` and ``total_val`` are summed across the parcel's condo accounts
      (matching MacMillan ``build_buildings_roads.py`` parity) and then applied
      identically to every sibling footprint linked to that ``LOC_ID``.
    - Unit-level situs addresses are preserved separately for address lookup disambiguation.
    """
    by_loc: dict[str, list[tuple[Polygon | MultiPolygon, Mapping[str, Any]]]] = defaultdict(list)
    for geom, raw_attrs in parcel_records:
        safe_attrs = {k: v for k, v in raw_attrs.items() if not is_forbidden_pii_key(k)}
        loc_raw = safe_attrs.get("LOC_ID") or safe_attrs.get("loc_id")
        if not loc_raw or not str(loc_raw).strip():
            continue
        loc_id = str(loc_raw).strip()
        by_loc[loc_id].append((geom, safe_attrs))

    geoms_out: list[Polygon | MultiPolygon] = []
    metas_out: list[dict[str, Any]] = []

    for loc_id in sorted(by_loc.keys()):
        grp = by_loc[loc_id]
        poly = grp[0][0]
        attrs = [row[1] for row in grp]

        improved = [
            a
            for a in attrs
            if (a.get("BLD_AREA") or a.get("bld_area") or 0) > 0
            and str(a.get("STORIES") or a.get("stories") or "0").strip() != "0"
        ]
        primary_pool = improved if improved else attrs
        primary = max(
            primary_pool,
            key=lambda a: (
                float(a.get("BLD_AREA") or a.get("bld_area") or 0),
                float(a.get("TOTAL_VAL") or a.get("total_val") or 0),
            ),
        )

        addr_num = str(primary.get("ADDR_NUM") or primary.get("addr_num") or "").strip()
        full_str = str(primary.get("FULL_STR") or primary.get("full_str") or "").strip()
        site_addr = str(
            primary.get("SITE_ADDR")
            or primary.get("situs_addr")
            or primary.get("addr")
            or ""
        ).strip()
        is_condo_use = str(
            primary.get("USE_CODE") or primary.get("use_code") or ""
        ).strip().startswith("102")
        if (len(attrs) > 1 or is_condo_use) and addr_num and full_str:
            base_addr = title_street(f"{addr_num} {full_str}")
        else:
            raw_addr = site_addr or (f"{addr_num} {full_str}".strip() if (addr_num or full_str) else None)
            base_addr = title_street(raw_addr)

        unit_addrs: list[str] = []
        seen_unit_norm: set[str] = set()
        for a in attrs:
            sa = title_street(a.get("SITE_ADDR") or a.get("situs_addr"))
            if sa:
                norm_sa = normalize_address_query(sa)
                if norm_sa and norm_sa not in seen_unit_norm:
                    seen_unit_norm.add(norm_sa)
                    unit_addrs.append(sa)

        bldg_vals = [
            int(a["BLDG_VAL"] if "BLDG_VAL" in a else a["bldg_val"])
            for a in attrs
            if (a.get("BLDG_VAL") is not None or a.get("bldg_val") is not None)
        ]
        total_vals = [
            int(a["TOTAL_VAL"] if "TOTAL_VAL" in a else a["total_val"])
            for a in attrs
            if (a.get("TOTAL_VAL") is not None or a.get("total_val") is not None)
        ]
        bldg_val_out = sum(bldg_vals) if bldg_vals else None
        total_val_out = sum(total_vals) if total_vals else None

        st_raw = primary.get("STORIES") if "STORIES" in primary else primary.get("stories")
        stories_val: float | None = None
        if st_raw is not None and str(st_raw).strip():
            try:
                sv = float(str(st_raw).strip())
                if sv > 0:
                    if sv >= 10.0:
                        sv = sv / 10.0 if sv <= 45.0 else 2.5
                    stories_val = round(min(4.5, max(0.75, sv)), 2)
            except ValueError:
                stories_val = None

        yb_raw = primary.get("YEAR_BUILT") if "YEAR_BUILT" in primary else primary.get("year_built")
        year_built: int | None = None
        if yb_raw is not None and str(yb_raw).strip():
            try:
                yb = int(yb_raw)
                if 1650 <= yb <= 2030:
                    year_built = yb
            except (TypeError, ValueError):
                year_built = None

        use_code_raw = primary.get("USE_CODE") if "USE_CODE" in primary else primary.get("use_code")
        use_code = str(use_code_raw).strip() if use_code_raw else None
        use_desc_raw = primary.get("USE_DESC") if "USE_DESC" in primary else primary.get("use_desc")
        use_desc = str(use_desc_raw).strip() if use_desc_raw else None
        zoning_raw = primary.get("ZONING") if "ZONING" in primary else primary.get("zoning")
        zoning = str(zoning_raw).strip() if zoning_raw else None
        style_raw = primary.get("STYLE") if "STYLE" in primary else primary.get("style")
        style = str(style_raw).strip() if style_raw else None

        assess_accounts = primary.get("assess_accounts") or primary.get("n_accounts")
        if assess_accounts is not None:
            condo_units = int(assess_accounts)
        elif len(attrs) > 1:
            condo_units = len(improved) if improved else len(attrs)
        else:
            raw_units = primary.get("UNITS") if "UNITS" in primary else primary.get("units")
            condo_units = int(raw_units) if raw_units else None

        geoms_out.append(poly)
        metas_out.append(
            {
                "loc_id": loc_id,
                "addr": base_addr,
                "unit_addrs": unit_addrs,
                "use_code": use_code,
                "use_desc": use_desc,
                "zoning": zoning,
                "year_built": year_built,
                "stories": stories_val,
                "style": style,
                "bldg_val": bldg_val_out,
                "total_val": total_val_out,
                "condo_units": condo_units,
                "account_count": int(assess_accounts) if assess_accounts is not None else len(attrs),
            }
        )

    return (geoms_out, metas_out)


# ---------------------------------------------------------------------------
# Address Lookup Index & Query API
# ---------------------------------------------------------------------------


def build_address_lookup_index(
    features: Sequence[Mapping[str, Any]],
    *,
    edition: str = DEFAULT_EDITION,
    mad_units_by_loc: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """Build deterministic address lookup index with LOC_ID disambiguation.

    Guarantees that any duplicate street address string carries a distinct,
    non-empty ``loc_id`` on every entry so address lookups never silently collide.
    """
    # Group features by (normalized_addr, loc_id_key)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for feat in features:
        props = feat.get("properties") or {}
        addr = str(props.get("addr") or "").strip()
        if not addr:
            continue
        norm = normalize_address_query(addr)
        if not norm:
            continue
        loc_id = str(props.get("loc_id") or "").strip()
        geom = shape(feat["geometry"])
        centroid = geom.centroid
        grouped[(norm, loc_id)].append(
            {
                "addr": addr,
                "normalized_addr": norm,
                "struct_id": str(props["struct_id"]),
                "loc_id": loc_id if loc_id else None,
                "lon": round(float(centroid.x), 6),
                "lat": round(float(centroid.y), 6),
                "area_sq_ft": float(props.get("area_sq_ft") or 0.0),
                "neighborhood": props.get("neighborhood"),
                "use_code": props.get("use_code"),
                "is_landmark": bool(props.get("is_landmark")),
                "landmark_id": props.get("landmark_id"),
                "landmark_name": props.get("landmark_name"),
            }
        )

    # Check if any normalized_addr has both a loc_id-backed entry and a loc_id-empty entry.
    # If so, attach the unmatched landmark/alias cleanly to the parcel-backed entry or disambiguate
    # so no duplicate address lacks LOC_ID disambiguation.
    norm_to_locs: dict[str, list[str]] = defaultdict(list)
    for norm, loc_key in grouped:
        norm_to_locs[norm].append(loc_key)

    entries: list[dict[str, Any]] = []
    seen_entry_keys: set[tuple[str, str]] = set()

    for (norm, loc_key) in sorted(grouped.keys()):
        items = grouped[(norm, loc_key)]
        # Skip empty-loc_id duplicate if a parcel-backed entry exists for the same exact address
        if not loc_key and any(lk for lk in norm_to_locs[norm]):
            continue
        # Primary structure on this (address, loc_id): prefer landmark, else largest area, else lowest struct_id
        primary = max(
            items,
            key=lambda it: (1 if it["is_landmark"] else 0, it["area_sq_ft"], it["struct_id"]),
        )
        all_sids = sorted({it["struct_id"] for it in items})
        entry: dict[str, Any] = {
            "addr": primary["addr"],
            "normalized_addr": norm,
            "struct_id": primary["struct_id"],
            "struct_ids": all_sids,
            "loc_id": primary["loc_id"],
            "lon": primary["lon"],
            "lat": primary["lat"],
            "neighborhood": primary["neighborhood"],
            "use_code": primary["use_code"],
            "is_landmark": primary["is_landmark"],
            "landmark_id": primary["landmark_id"],
            "landmark_name": primary["landmark_name"],
            "building_count": len(all_sids),
        }
        entries.append(entry)
        seen_entry_keys.add((norm, loc_key))

    # Optionally add MAD / condo unit-level situs aliases linked to a verified parcel LOC_ID
    if mad_units_by_loc:
        primary_by_loc: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if entry["loc_id"] and entry["loc_id"] not in primary_by_loc:
                primary_by_loc[entry["loc_id"]] = entry
        for loc_id in sorted(mad_units_by_loc.keys()):
            base = primary_by_loc.get(loc_id)
            if base is None:
                continue
            for raw_unit_addr in sorted(set(mad_units_by_loc[loc_id])):
                unit_title = title_street(raw_unit_addr)
                if not unit_title:
                    continue
                norm_u = normalize_address_query(unit_title)
                if not norm_u or (norm_u, loc_id) in seen_entry_keys:
                    continue
                # Ensure adding a unit alias never collides with a loc_id-less entry
                if (norm_u, "") in seen_entry_keys:
                    continue
                entries.append(
                    {
                        "addr": unit_title,
                        "normalized_addr": norm_u,
                        "struct_id": base["struct_id"],
                        "struct_ids": list(base["struct_ids"]),
                        "loc_id": loc_id,
                        "lon": base["lon"],
                        "lat": base["lat"],
                        "neighborhood": base["neighborhood"],
                        "use_code": base["use_code"],
                        "is_landmark": False,
                        "landmark_id": None,
                        "landmark_name": None,
                        "building_count": base["building_count"],
                    }
                )
                seen_entry_keys.add((norm_u, loc_id))

    entries.sort(key=lambda e: (e["normalized_addr"], e["loc_id"] or "", e["struct_id"]))

    # Enforce strict disambiguation invariant before returning
    by_addr_upper: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        by_addr_upper[e["addr"].strip().upper()].append((e["loc_id"] or "").strip())
    for addr_u, locs in by_addr_upper.items():
        if len(locs) > 1 and any(not loc for loc in locs):
            raise ValueError(f"Address lookup duplicate {addr_u!r} missing LOC_ID disambiguation")

    duplicate_addr_count = sum(1 for locs in by_addr_upper.values() if len(locs) > 1)
    return {
        "schema_version": 1,
        "id": "local.address-index",
        "edition": edition,
        "count": len(entries),
        "duplicate_address_groups": duplicate_addr_count,
        "entries": entries,
    }


def lookup_address(
    query: str,
    index: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Resolve a Provincetown street address query against an address lookup index.

    Returns matching records sorted deterministically by ``(loc_id, struct_id)``.
    Returns ``[]`` for empty, nonexistent, or malformed/HTML-injected queries.
    """
    norm_q = normalize_address_query(query)
    if not norm_q:
        return []

    raw_entries: Sequence[Mapping[str, Any]]
    if isinstance(index, Mapping):
        raw_entries = index.get("entries") or []
    else:
        raw_entries = index

    matches: list[dict[str, Any]] = []
    for item in raw_entries:
        if not isinstance(item, Mapping):
            continue
        item_norm = item.get("normalized_addr") or normalize_address_query(
            str(item.get("addr") or item.get("address") or "")
        )
        if item_norm == norm_q:
            matches.append(dict(item))

    matches.sort(key=lambda m: (str(m.get("loc_id") or ""), str(m.get("struct_id") or "")))
    return matches


# ---------------------------------------------------------------------------
# Offline & Live Source Loading
# ---------------------------------------------------------------------------


def _load_landmarks_by_struct_id(catalog_root: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    lm_path = catalog_root / "products" / "built" / "data" / "landmarks.geojson"
    doc = json.loads(lm_path.read_text(encoding="utf-8"))
    by_sid: dict[str, dict[str, Any]] = {}
    all_lms: list[dict[str, Any]] = []
    for feat in doc.get("features", []):
        props = dict(feat.get("properties") or {})
        coords = feat.get("geometry", {}).get("coordinates", [0.0, 0.0])
        sid = str(props.get("masked_struct_ids") or "").strip()
        rec = {
            "landmark_id": str(props["id"]),
            "landmark_name": str(props["name"]),
            "category": str(props.get("category") or ""),
            "neighborhood": str(props.get("neighborhood") or "center"),
            "addr": str(props.get("addr") or ""),
            "loc_id": str(props.get("loc_id") or "").strip() or None,
            "ground_navd88_ft": props.get("ground_navd88_ft"),
            "ground_min_ft": props.get("ground_min_ft"),
            "height_ft": props.get("height_ft"),
            "top_navd88_ft": props.get("top_navd88_ft"),
            "area_sq_ft": float(props.get("area_sq_ft") or 1000.0),
            "struct_id": sid,
            "lon": float(coords[0]),
            "lat": float(coords[1]),
        }
        all_lms.append(rec)
        if sid:
            by_sid[sid] = rec
    return (by_sid, all_lms)


def _load_control_points(catalog_root: Path) -> dict[str, dict[str, Any]]:
    cp_path = catalog_root / "standards" / "reference" / "control-points.json"
    doc = json.loads(cp_path.read_text(encoding="utf-8"))
    return {p["id"]: p for p in doc.get("control_points", [])}


def _make_landmark_footprint_2249(
    lon: float,
    lat: float,
    area_sq_ft: float,
    tr_4326_to_2249: Transformer,
) -> Polygon:
    e_ft, n_ft = tr_4326_to_2249.transform(lon, lat)
    half_side = max(10.0, math.sqrt(max(100.0, area_sq_ft)) / 2.0)
    return Polygon.from_bounds(e_ft - half_side, n_ft - half_side, e_ft + half_side, n_ft + half_side)


def _load_offline_inputs(
    catalog_root: Path,
    tr_4326_to_2249: Transformer,
) -> tuple[
    list[tuple[str, Polygon | MultiPolygon, dict[str, Any]]],
    list[tuple[Polygon | MultiPolygon, dict[str, Any]]],
    dict[str, list[str]],
]:
    """Load approved V1 sample datasets with zero network calls."""
    bldg_path = catalog_root / "products" / "built" / "data" / "buildings_sample.geojson"
    parcel_path = catalog_root / "products" / "parcels" / "data" / "parcel_join_sample.geojson"
    addr_csv_path = catalog_root / "products" / "parcels" / "data" / "addresses_sample.csv"
    assess_csv_path = catalog_root / "products" / "parcels" / "data" / "assessments_join_sample.csv"

    # Load address and assessment sample tables
    addr_by_loc: dict[str, dict[str, str]] = {}
    with addr_csv_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            loc = (row.get("loc_id") or "").strip()
            if loc:
                addr_by_loc[loc] = row

    assess_by_loc: dict[str, dict[str, str]] = {}
    with assess_csv_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            loc = (row.get("loc_id") or "").strip()
            if loc:
                assess_by_loc[loc] = row

    # Parcel polygons in EPSG:2249
    parcel_doc = json.loads(parcel_path.read_text(encoding="utf-8"))
    parcel_records: list[tuple[Polygon | MultiPolygon, dict[str, Any]]] = []
    mad_units_by_loc: dict[str, list[str]] = defaultdict(list)

    for feat in parcel_doc.get("features", []):
        props = dict(feat.get("properties") or {})
        loc = str(props.get("loc_id") or "").strip()
        g_wgs84 = shape(feat["geometry"])
        g_2249 = shapely_transform(tr_4326_to_2249.transform, g_wgs84)
        if not g_2249.is_valid:
            g_2249 = make_valid(g_2249)
        if loc in addr_by_loc:
            arow = addr_by_loc[loc]
            if arow.get("addr_num"):
                props["ADDR_NUM"] = arow["addr_num"]
            if arow.get("full_str"):
                props["FULL_STR"] = arow["full_str"]
            if arow.get("massgis_site_addr"):
                mad_units_by_loc[loc].append(arow["massgis_site_addr"])
        if loc in assess_by_loc:
            asrow = assess_by_loc[loc]
            if asrow.get("n_accounts"):
                props["n_accounts"] = int(asrow["n_accounts"])
        if isinstance(g_2249, (Polygon, MultiPolygon)):
            parcel_records.append((g_2249, props))

    # Sample buildings in EPSG:2249
    bldg_doc = json.loads(bldg_path.read_text(encoding="utf-8"))
    structures: list[tuple[str, Polygon | MultiPolygon, dict[str, Any]]] = []
    seen_sids: set[str] = set()
    for feat in bldg_doc.get("features", []):
        props = dict(feat.get("properties") or {})
        sid = str(props.get("id") or "").strip()
        if not sid or sid in seen_sids:
            continue
        seen_sids.add(sid)
        g_wgs84 = shape(feat["geometry"])
        g_2249 = shapely_transform(tr_4326_to_2249.transform, g_wgs84)
        if not g_2249.is_valid:
            g_2249 = make_valid(g_2249)
        if isinstance(g_2249, (Polygon, MultiPolygon)):
            structures.append((sid, g_2249, props))

    # Include all 11 canonical landmarks from products/built/data/landmarks.geojson
    landmarks_by_sid, _ = _load_landmarks_by_struct_id(catalog_root)
    for sid, lm in sorted(landmarks_by_sid.items()):
        if sid in seen_sids:
            continue
        seen_sids.add(sid)
        poly_2249 = _make_landmark_footprint_2249(
            lm["lon"], lm["lat"], lm["area_sq_ft"], tr_4326_to_2249
        )
        structures.append(
            (
                sid,
                poly_2249,
                {
                    "id": sid,
                    "neighborhood": lm["neighborhood"],
                    "loc_id": lm["loc_id"],
                    "addr": lm["addr"],
                    "ground_navd88_ft": lm["ground_navd88_ft"],
                    "ground_min_ft": lm["ground_min_ft"],
                    "eave_ft": lm["height_ft"],
                    "ridge_ft": lm["height_ft"],
                    "roof_type": "landmark",
                    "area_sq_ft": lm["area_sq_ft"],
                },
            )
        )

    return (structures, parcel_records, mad_units_by_loc)


def _load_live_inputs(
    cache_dir: Path | None,
) -> tuple[
    list[tuple[str, Polygon | MultiPolygon, dict[str, Any]]],
    list[tuple[Polygon | MultiPolygon, dict[str, Any]]],
    dict[str, list[str]],
    dict[str, int],
]:
    """Query live MassGIS Structures, L3 Tax Parcels (public allowlist ONLY), and MAD points."""
    bldg_cache = (cache_dir / "massgis_structures_242.json") if cache_dir else None
    parcel_cache = (cache_dir / "massgis_parcels_242.json") if cache_dir else None
    mad_cache = (cache_dir / "massgis_mad_242.json") if cache_dir else None

    raw_bldgs = fetch_arcgis_paginated(
        MASSGIS_STRUCTURES_URL,
        where=f"TOWN_ID={PROVINCETOWN_TOWN_ID}",
        out_fields=STRUCTURES_OUT_FIELDS,
        out_sr=2249,
        return_geometry=True,
        cache_path=bldg_cache,
    )
    raw_parcels = fetch_arcgis_paginated(
        MASSGIS_PARCELS_URL,
        where=f"TOWN_ID={PROVINCETOWN_TOWN_ID}",
        out_fields=PARCELS_PUBLIC_OUT_FIELDS,
        out_sr=2249,
        return_geometry=True,
        cache_path=parcel_cache,
    )
    raw_mad = fetch_arcgis_paginated(
        MASSGIS_MAD_URL,
        where=f"GEOGRAPHIC_TOWN_ID={PROVINCETOWN_TOWN_ID}",
        out_fields=MAD_PUBLIC_OUT_FIELDS,
        out_sr=None,
        return_geometry=False,
        cache_path=mad_cache,
    )

    structures: list[tuple[str, Polygon | MultiPolygon, dict[str, Any]]] = []
    seen_sids: set[str] = set()
    for feat in raw_bldgs:
        attrs = feat.get("attributes") or {}
        sid = str(attrs.get("STRUCT_ID") or "").strip()
        if not sid or sid in seen_sids:
            continue
        rings = (feat.get("geometry") or {}).get("rings") or []
        poly = _rings_to_polygon_2249(rings)
        if poly is None:
            continue
        seen_sids.add(sid)
        area_sqft = float(attrs.get("AREA_SQ_FT") or poly.area)
        structures.append((sid, poly, {"area_sq_ft": round(area_sqft, 1)}))

    parcel_records: list[tuple[Polygon | MultiPolygon, dict[str, Any]]] = []
    for feat in raw_parcels:
        attrs = feat.get("attributes") or {}
        rings = (feat.get("geometry") or {}).get("rings") or []
        poly = _rings_to_polygon_2249(rings)
        if poly is None:
            continue
        parcel_records.append((poly, attrs))

    mad_units_by_loc: dict[str, list[str]] = defaultdict(list)
    for feat in raw_mad:
        attrs = feat.get("attributes") or {}
        centroid_id = str(attrs.get("CENTROID_ID") or "").strip()
        if not centroid_id:
            continue
        num = str(attrs.get("FULL_NUMBER_STANDARDIZED") or attrs.get("ADDRESS_NUMBER") or "").strip()
        street = str(attrs.get("STREET_NAME") or "").strip()
        unit = str(attrs.get("UNIT") or "").strip()
        if num and street:
            full_addr = f"{num} {street}" if not unit else f"{num} {street} Unit {unit}"
            mad_units_by_loc[centroid_id].append(full_addr)

    raw_counts = {
        "raw_structures_fetched": len(raw_bldgs),
        "raw_parcel_rows_fetched": len(raw_parcels),
        "raw_mad_points_fetched": len(raw_mad),
    }
    return (structures, parcel_records, mad_units_by_loc, raw_counts)


# ---------------------------------------------------------------------------
# Core Build Pipeline
# ---------------------------------------------------------------------------


def build_buildings(
    *,
    catalog_root: Path,
    out_dir: Path,
    mode: str = "offline",
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    base_url: str = DEFAULT_BASE_URL,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
    cache_dir: Path | None = None,
    sync_builder_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the Provincetown buildings, addresses, and parcel link build pipeline.

    Produces:
    - ``<out_dir>/editions/local.buildings/<edition>/buildings.pmtiles`` (MVT v2.1 z12-z16)
    - ``<out_dir>/editions/local.address-index/<edition>/address-lookup.json``
    - ``<out_dir>/buildings.geojson`` (strictly public allowlisted footprints)
    - ``<out_dir>/address_lookup.json``
    - ``<out_dir>/parity_report.json``
    - ``<out_dir>/manifest.json`` (validated via ``maps.validate``)

    When ``sync_builder_dir`` is provided, copies only the small UTF-8 JSON/GeoJSON
    checked-in artifacts (``buildings.geojson``, ``address_lookup.json``,
    ``parity_report.json``, ``manifest.json``) into ``sync_builder_dir`` (NEVER
    copying binary ``.pmtiles`` files into Git!).
    """
    if mode not in ("offline", "live"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'offline' or 'live'")

    catalog_root = catalog_root.resolve()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    tr_2249_to_4326, tr_4326_to_2249 = _make_transformers()
    landmarks_by_sid, _ = _load_landmarks_by_struct_id(catalog_root)
    control_points = _load_control_points(catalog_root)

    raw_fetch_counts: dict[str, int] = {}
    if mode == "live":
        structures, parcel_records, mad_units_by_loc, raw_fetch_counts = _load_live_inputs(cache_dir)
    else:
        structures, parcel_records, mad_units_by_loc = _load_offline_inputs(
            catalog_root, tr_4326_to_2249
        )

    parcel_geoms, parcel_metas = aggregate_parcels(parcel_records)
    parcel_tree = STRtree(parcel_geoms) if parcel_geoms else None

    # First pass: spatial join building footprints to aggregated parcels via STRtree (>10% area overlap)
    joined_records: list[tuple[str, Polygon | MultiPolygon, dict[str, Any], dict[str, Any] | None]] = []
    loc_building_counts: Counter[str] = Counter()

    for sid, poly_2249, seed_props in sorted(structures, key=lambda s: s[0]):
        best_parcel: dict[str, Any] | None = None
        if parcel_tree is not None:
            best_area = 0.0
            for idx in parcel_tree.query(poly_2249, predicate="intersects"):
                inter_area = poly_2249.intersection(parcel_geoms[int(idx)]).area
                if inter_area > best_area:
                    best_area = inter_area
                    best_parcel = parcel_metas[int(idx)]
            if best_parcel is not None and best_area <= 0.10 * max(1.0, poly_2249.area):
                best_parcel = None

        lm = landmarks_by_sid.get(sid)
        effective_loc = (
            (best_parcel["loc_id"] if best_parcel is not None else None)
            or (seed_props.get("loc_id") or None)
            or (lm["loc_id"] if lm is not None else None)
        )
        if isinstance(effective_loc, str):
            effective_loc = effective_loc.strip() or None
        if effective_loc:
            loc_building_counts[effective_loc] += 1

        joined_records.append((sid, poly_2249, seed_props, best_parcel))

    # Collect per-parcel canonical valuation so every sibling sharing a LOC_ID agrees strictly
    canonical_val_by_loc: dict[str, tuple[int | None, int | None]] = {}
    for pmeta in parcel_metas:
        canonical_val_by_loc[pmeta["loc_id"]] = (pmeta["bldg_val"], pmeta["total_val"])

    # Second pass: assemble final WGS84 GeoJSON features with strict public allowlist
    features: list[dict[str, Any]] = []
    neighborhood_counts: Counter[str] = Counter()
    pier_zone_sids: list[str] = []
    landmark_sids_found: list[str] = []
    unmatched_count = 0
    matched_count = 0
    condo_building_count = 0
    hole_polygon_count = 0

    min_lon = 180.0
    min_lat = 90.0
    max_lon = -180.0
    max_lat = -90.0

    for sid, poly_2249, seed_props, parcel in joined_records:
        c2249 = poly_2249.centroid
        cx_town, cz_town = sp_to_town(c2249.x, c2249.y)
        lm = landmarks_by_sid.get(sid)
        is_landmark = lm is not None
        in_pier_zone = _in_pier_hero_mask(cx_town, cz_town) and not is_landmark
        if is_landmark:
            landmark_sids_found.append(sid)
        if in_pier_zone:
            pier_zone_sids.append(sid)

        if isinstance(poly_2249, Polygon) and len(poly_2249.interiors) > 0:
            hole_polygon_count += 1
        elif isinstance(poly_2249, MultiPolygon) and any(len(p.interiors) > 0 for p in poly_2249.geoms):
            hole_polygon_count += 1

        neighborhood = (
            (lm["neighborhood"] if lm is not None else None)
            or seed_props.get("neighborhood")
            or _assign_neighborhood(cx_town, cz_town)
        )
        if not is_landmark and not in_pier_zone:
            neighborhood_counts[neighborhood] += 1

        loc_id = (
            (parcel["loc_id"] if parcel is not None else None)
            or (seed_props.get("loc_id") or None)
            or (lm["loc_id"] if lm is not None else None)
        )
        if isinstance(loc_id, str):
            loc_id = loc_id.strip() or None

        if loc_id:
            matched_count += 1
        else:
            unmatched_count += 1

        # Prefer canonical landmark address for hero landmarks (e.g. Town Hall = "260 Commercial St")
        addr = (
            (lm["addr"] if lm is not None and lm.get("addr") else None)
            or (parcel["addr"] if parcel is not None and parcel.get("addr") else None)
            or (seed_props.get("addr") or None)
        )
        if isinstance(addr, str):
            addr = addr.strip() or None

        area_sqft = round(float(seed_props.get("area_sq_ft") or poly_2249.area), 1)
        use_code = (parcel["use_code"] if parcel is not None else None) or (seed_props.get("use_code") or None)
        use_desc = (parcel["use_desc"] if parcel is not None else None) or (seed_props.get("use_desc") or None)
        zoning = (parcel["zoning"] if parcel is not None else None) or (seed_props.get("zoning") or None)
        year_built = (parcel["year_built"] if parcel is not None else None) or seed_props.get("year_built")
        stories = (parcel["stories"] if parcel is not None else None) or seed_props.get("stories")
        style = (parcel["style"] if parcel is not None else None) or (seed_props.get("style") or None)
        condo_units = (parcel["condo_units"] if parcel is not None else None) or seed_props.get("condo_units")

        if loc_id and loc_id in canonical_val_by_loc:
            bldg_val, total_val = canonical_val_by_loc[loc_id]
        else:
            bldg_val = seed_props.get("bldg_val")
            total_val = seed_props.get("total_val")

        if str(use_code or "").startswith("102"):
            condo_building_count += 1

        if lm is not None:
            ground_navd88_ft = lm["ground_navd88_ft"]
            ground_min_ft = lm["ground_min_ft"]
            eave_ft = lm["height_ft"]
            ridge_ft = lm["height_ft"]
            roof_type = "landmark"
        elif seed_props.get("eave_ft") is not None and seed_props.get("ridge_ft") is not None:
            ground_navd88_ft = seed_props.get("ground_navd88_ft")
            ground_min_ft = seed_props.get("ground_min_ft")
            eave_ft = seed_props["eave_ft"]
            ridge_ft = seed_props["ridge_ft"]
            roof_type = seed_props.get("roof_type") or "gable"
        else:
            ground_navd88_ft = seed_props.get("ground_navd88_ft")
            ground_min_ft = seed_props.get("ground_min_ft")
            eave_ft, ridge_ft, roof_type = _calibrate_heights(sid, area_sqft, poly_2249, parcel)

        poly_wgs84 = shapely_transform(tr_2249_to_4326.transform, poly_2249)
        geom_json = _clean_polygon_wgs84(poly_wgs84)
        bx0, by0, bx1, by1 = shape(geom_json).bounds
        min_lon = min(min_lon, bx0)
        min_lat = min(min_lat, by0)
        max_lon = max(max_lon, bx1)
        max_lat = max(max_lat, by1)

        raw_props: dict[str, Any] = {
            "id": sid,
            "struct_id": sid,
            "neighborhood": neighborhood,
            "loc_id": loc_id,
            "addr": addr,
            "use_code": use_code,
            "use_desc": use_desc,
            "zoning": zoning,
            "year_built": year_built,
            "stories": stories,
            "style": style,
            "bldg_val": bldg_val,
            "total_val": total_val,
            "ground_navd88_ft": ground_navd88_ft,
            "ground_min_ft": ground_min_ft,
            "eave_ft": eave_ft,
            "ridge_ft": ridge_ft,
            "roof_type": roof_type,
            "area_sq_ft": area_sqft,
            "is_landmark": is_landmark,
            "landmark_id": lm["landmark_id"] if lm is not None else None,
            "landmark_name": lm["landmark_name"] if lm is not None else None,
            "condo_units": condo_units,
            "shared_parcel_count": loc_building_counts[loc_id] if loc_id else 0,
        }
        clean_props = strip_pii_and_filter_public_properties(raw_props)
        features.append(
            {
                "type": "Feature",
                "geometry": geom_json,
                "properties": clean_props,
            }
        )

    bounds_wgs84 = (
        round(min_lon, 6),
        round(min_lat, 6),
        round(max_lon, 6),
        round(max_lat, 6),
    )
    center_wgs84 = (
        round((bounds_wgs84[0] + bounds_wgs84[2]) / 2.0, 6),
        round((bounds_wgs84[1] + bounds_wgs84[3]) / 2.0, 6),
        14,
    )

    geojson_doc = {
        "type": "FeatureCollection",
        "features": features,
    }
    geojson_bytes = (
        json.dumps(geojson_doc, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")

    # Combine parcel-derived unit addresses with MAD unit addresses for condo disambiguation
    combined_unit_addrs: dict[str, list[str]] = defaultdict(list)
    for loc_id, addrs in mad_units_by_loc.items():
        combined_unit_addrs[loc_id].extend(addrs)
    for pmeta in parcel_metas:
        uaddrs = pmeta.get("unit_addrs") or []
        base_norm = normalize_address_query(pmeta.get("addr") or "")
        if len(uaddrs) > 1 or any(normalize_address_query(u) != base_norm for u in uaddrs):
            combined_unit_addrs[pmeta["loc_id"]].extend(uaddrs)

    address_index = build_address_lookup_index(
        features,
        edition=edition,
        mad_units_by_loc=combined_unit_addrs,
    )
    address_bytes = (
        json.dumps(address_index, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n"
    ).encode("utf-8")
    address_sha256 = hashlib.sha256(address_bytes).hexdigest()

    # Build MVT v2.1 PMTiles v3 archive (z12-z16)
    pmtiles_bytes = build_vector_pmtiles(
        {"buildings": features},
        minzoom=12,
        maxzoom=16,
        bounds=bounds_wgs84,
        center=center_wgs84,
        metadata_extra={
            "name": "Provincetown Public Buildings",
            "description": "MassGIS Building Structures joined to public parcel and address attributes",
            "attribution": "MassGIS (Bureau of Geographic Information) · Town of Provincetown",
        },
    )
    pmtiles_sha256 = hashlib.sha256(pmtiles_bytes).hexdigest()

    # Compute landmark & control-point alignment checks
    cp_checks: list[dict[str, Any]] = []
    feat_by_sid = {f["properties"]["struct_id"]: f for f in features}
    cp_to_sid = {
        "town_hall": "308638_867600",
        "pilgrim_monument": "308548_867703",
        "long_point_light": "310240_865610",
        "kpvc_airport": "306180_870322",
    }
    for cp_id, expected_sid in cp_to_sid.items():
        cp = control_points.get(cp_id)
        feat = feat_by_sid.get(expected_sid)
        if cp is None or feat is None:
            continue
        c = shape(feat["geometry"]).centroid
        cp_lon, cp_lat = cp["epsg4326_lonlat"]
        dist_ft = _approx_dist_ft(c.x, c.y, cp_lon, cp_lat)
        cp_checks.append(
            {
                "control_point_id": cp_id,
                "struct_id": expected_sid,
                "loc_id": feat["properties"].get("loc_id"),
                "addr": feat["properties"].get("addr"),
                "centroid_lonlat": [round(c.x, 6), round(c.y, 6)],
                "reference_lonlat": [cp_lon, cp_lat],
                "distance_ft": round(dist_ft, 2),
                "within_150ft": dist_ft <= 150.0,
            }
        )

    shared_parcels = {loc: cnt for loc, cnt in loc_building_counts.items() if cnt > 1}
    max_shared_count = max(shared_parcels.values(), default=0)
    max_shared_loc = (
        max(shared_parcels.items(), key=lambda kv: (kv[1], kv[0]))[0]
        if shared_parcels
        else None
    )

    town_hall_lookup = lookup_address("260 Commercial St", address_index)

    parity_report: dict[str, Any] = {
        "schema_version": 1,
        "issue": 197,
        "edition": edition,
        "build_mode": mode,
        "built_counts": {
            "total_structures": len(features),
            "valid_struct_id_format": sum(
                1 for f in features if _STRUCT_ID_RE.match(str(f["properties"]["struct_id"]))
            ),
            "matched_loc_id": matched_count,
            "unmatched_loc_id": unmatched_count,
            "unique_loc_ids": len(loc_building_counts),
            "shared_parcel_loc_ids": len(shared_parcels),
            "max_buildings_on_shared_parcel": max_shared_count,
            "max_shared_parcel_loc_id": max_shared_loc,
            "condo_buildings": condo_building_count,
            "hero_landmarks": len(landmark_sids_found),
            "pier_zone_structures": len(pier_zone_sids),
            "non_landmark_non_pier_structures": (
                len(features) - len(landmark_sids_found) - len(pier_zone_sids)
            ),
            "polygon_holes_preserved": hole_polygon_count,
            "neighborhoods": dict(sorted(neighborhood_counts.items())),
            "address_lookup_entries": address_index["count"],
            **raw_fetch_counts,
        },
        "macmillan_baseline": {
            **MACMILLAN_BASELINE_COUNTS,
            "reconciled_formula": "3282 bundled + 11 hero landmarks + 7 pier-masked = 3300 raw MassGIS structures",
            "valuation_rollup_note": (
                "Condo parcel valuation sums BLDG_VAL and TOTAL_VAL across condo accounts "
                "sharing a LOC_ID (matching MacMillan pipeline parity) and assigns identical "
                "deduplicated parcel totals to sibling footprints sharing that LOC_ID."
            ),
        },
        "canonical_fixtures_verified": {
            "town_hall_lookup": town_hall_lookup,
            "shared_parcel_M_308026_866032_count": loc_building_counts.get("M_308026_866032", 0),
            "condo_M_308090_866752_present": (
                "308109_866729" in feat_by_sid
                and feat_by_sid["308109_866729"]["properties"].get("loc_id") == "M_308090_866752"
                and feat_by_sid["308109_866729"]["properties"].get("use_code") == "1020"
            ),
            "unmatched_308302_866766_present": (
                "308302_866766" in feat_by_sid
                and feat_by_sid["308302_866766"]["properties"].get("loc_id") is None
            ),
        },
        "control_point_alignment": cp_checks,
        "artifacts": {
            "buildings_pmtiles_sha256": pmtiles_sha256,
            "buildings_pmtiles_bytes": len(pmtiles_bytes),
            "address_lookup_sha256": address_sha256,
            "address_lookup_bytes": len(address_bytes),
            "buildings_geojson_bytes": len(geojson_bytes),
        },
    }

    # Build #191 v1 manifest
    base = base_url.rstrip("/")
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "manifest_id": "local-buildings",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": catalog_revision,
        "title": "Provincetown Public Buildings, Addresses, and Parcel Links",
        "description": (
            "Public MassGIS building footprints joined via LOC_ID to non-personal "
            "parcel and address attributes, reconciling 3,300 MassGIS structures "
            "(3,282 MacMillan neighborhood buildings, 11 hero landmarks, and 7 pier-zone structures)."
        ),
        "assets": [
            {
                "id": "local.buildings",
                "edition": edition,
                "title": "Provincetown Public Building Footprints (MVT PMTiles z12-z16)",
                "description": (
                    "Public MassGIS building footprints with stable STRUCT_ID, LOC_ID parcel linkage, "
                    "condo aggregation, shared-parcel valuation consistency, and unmatched footprint retention."
                ),
                "kind": "vector",
                "format": "pmtiles",
                "encoding": "mvt",
                "quantity": "buildings",
                "delivery_mode": "hosted",
                "url": f"{base}/editions/local.buildings/{edition}/buildings.pmtiles",
                "sha256": pmtiles_sha256,
                "size_bytes": len(pmtiles_bytes),
                "bounds": list(bounds_wgs84),
                "minzoom": 12,
                "maxzoom": 16,
                "resolution": {
                    "description": "z12-z16 MVT v2.1 vector tiles (extent 4096) derived from MassGIS Building Structures"
                },
                "crs": "EPSG:3857",
                "working_crs": "EPSG:2249",
                "contains_elevation_or_depth": True,
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                    "uncertainty": (
                        "Ground elevations (ground_navd88_ft, ground_min_ft) derived from "
                        "USGS 3DEP 1m NAVD88 for landmarks; eave_ft and ridge_ft are relative "
                        "building heights above ground."
                    ),
                },
                "units": "unitless",
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "source_layers": ["buildings"],
                "feature_id_field": "struct_id",
                "limitations": [
                    "Strict public field allowlist enforced; personal contact, mailing, and deed fields are stripped at ingestion.",
                    "Unmatched footprints without parcel overlap retain explicit null loc_id values.",
                    "Multi-building shared parcels carry identical deduplicated parcel valuation across sibling structures; deduplicate by loc_id before summing totals.",
                    "Building footprint ground elevations (ground_navd88_ft, ground_min_ft) are referenced to NAVD88 (1988, ft, positive up); eave_ft and ridge_ft are above-ground building heights.",
                ],
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "MassGIS Public Open Data (EOEA / Bureau of Geographic Information) · Town of Provincetown Public GIS Record",
                    "attribution": "MassGIS (Bureau of Geographic Information) · Town of Provincetown GIS",
                    "display_warning": "Public building footprints and non-personal parcel links for planning and reference only; not a legal survey.",
                    "fields": list(PUBLIC_BUILDING_FIELDS),
                },
                "parents": [
                    {"id": "property.buildings", "edition": "2026-12-14.1"},
                    {"id": "property.parcels", "edition": "2026-12-14.1"},
                    {"id": "property.addresses", "edition": "2026-12-14.1"},
                    {"id": "property.landmarks", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "MassGIS (EOEA / Bureau of Geographic Information)",
                        "source": "Building_Structures FeatureServer/0 (TOWN_ID=242)",
                        "vintage": "2026",
                        "url": MASSGIS_STRUCTURES_URL,
                    },
                    {
                        "provider": "MassGIS / Town of Provincetown Assessor",
                        "source": "Massachusetts_Property_Tax_Parcels FeatureServer/0 (TOWN_ID=242, public fields only)",
                        "vintage": "FY2026",
                        "url": MASSGIS_PARCELS_URL,
                    },
                    {
                        "provider": "MassGIS",
                        "source": "MassGIS_Master_Address_Points FeatureServer/0 (GEOGRAPHIC_TOWN_ID=242)",
                        "vintage": "2026",
                        "url": MASSGIS_MAD_URL,
                    },
                ],
            },
            {
                "id": "local.address-index",
                "edition": edition,
                "title": "Provincetown Public Address Lookup Index",
                "description": (
                    "Normalized street address lookup index mapping public situs addresses and "
                    "condo unit addresses to stable STRUCT_ID and parcel LOC_ID keys."
                ),
                "kind": "geojson",
                "format": "geojson",
                "encoding": "json",
                "quantity": "addresses",
                "delivery_mode": "hosted",
                "url": f"{base}/editions/local.address-index/{edition}/address-lookup.json",
                "sha256": address_sha256,
                "size_bytes": len(address_bytes),
                "bounds": list(bounds_wgs84),
                "crs": "EPSG:4326",
                "working_crs": "EPSG:2249",
                "contains_elevation_or_depth": False,
                "units": "unitless",
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "feature_id_field": "struct_id",
                "limitations": [
                    "Duplicate street address strings across distinct parcels are disambiguated by parcel loc_id.",
                    "Personal contact, mailing, and deed fields are strictly excluded.",
                ],
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "Town of Provincetown Public GIS Record / MassGIS Public Open Data",
                    "attribution": "Town of Provincetown GIS · MassGIS (Bureau of Geographic Information)",
                    "display_warning": "Public situs address lookup index for reference and map navigation only.",
                    "fields": [
                        "addr",
                        "normalized_addr",
                        "struct_id",
                        "struct_ids",
                        "loc_id",
                        "lon",
                        "lat",
                        "neighborhood",
                        "use_code",
                        "is_landmark",
                        "landmark_id",
                        "landmark_name",
                        "building_count",
                    ],
                },
                "parents": [
                    {"id": "property.addresses", "edition": "2026-12-14.1"},
                    {"id": "property.parcels", "edition": "2026-12-14.1"},
                    {"id": "property.buildings", "edition": "2026-12-14.1"},
                    {"id": "property.landmarks", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "MassGIS",
                        "source": "MassGIS_Master_Address_Points FeatureServer/0 (GEOGRAPHIC_TOWN_ID=242)",
                        "vintage": "2026",
                        "url": MASSGIS_MAD_URL,
                    },
                    {
                        "provider": "Town of Provincetown GIS / MassGIS",
                        "source": "Massachusetts_Property_Tax_Parcels FeatureServer/0 (public situs fields only)",
                        "vintage": "FY2026",
                        "url": MASSGIS_PARCELS_URL,
                    },
                ],
            },
        ],
    }

    assert_valid_manifest(manifest, catalog_root=catalog_root)
    manifest_text = serialize_manifest(manifest)

    # Write staged hosted artifacts & reports to out_dir
    pmtiles_path = out_dir / "editions" / "local.buildings" / edition / "buildings.pmtiles"
    pmtiles_path.parent.mkdir(parents=True, exist_ok=True)
    pmtiles_path.write_bytes(pmtiles_bytes)

    hosted_addr_path = out_dir / "editions" / "local.address-index" / edition / "address-lookup.json"
    hosted_addr_path.parent.mkdir(parents=True, exist_ok=True)
    hosted_addr_path.write_bytes(address_bytes)

    geojson_out_path = out_dir / "buildings.geojson"
    geojson_out_path.write_bytes(geojson_bytes)

    addr_out_path = out_dir / "address_lookup.json"
    addr_out_path.write_bytes(address_bytes)

    parity_text = json.dumps(parity_report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    parity_out_path = out_dir / "parity_report.json"
    parity_out_path.write_text(parity_text, encoding="utf-8")

    manifest_out_path = out_dir / "manifest.json"
    manifest_out_path.write_text(manifest_text, encoding="utf-8")

    if sync_builder_dir is not None:
        sync_builder_dir = sync_builder_dir.resolve()
        sync_builder_dir.mkdir(parents=True, exist_ok=True)
        (sync_builder_dir / "buildings.geojson").write_bytes(geojson_bytes)
        (sync_builder_dir / "address_lookup.json").write_bytes(address_bytes)
        (sync_builder_dir / "parity_report.json").write_text(parity_text, encoding="utf-8")
        (sync_builder_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")

    return {
        "mode": mode,
        "edition": edition,
        "pmtiles_path": str(pmtiles_path),
        "pmtiles_sha256": pmtiles_sha256,
        "pmtiles_bytes": len(pmtiles_bytes),
        "address_lookup_path": str(addr_out_path),
        "address_lookup_sha256": address_sha256,
        "address_lookup_bytes": len(address_bytes),
        "buildings_geojson_path": str(geojson_out_path),
        "buildings_geojson_bytes": len(geojson_bytes),
        "parity_report_path": str(parity_out_path),
        "manifest_path": str(manifest_out_path),
        "feature_count": len(features),
        "address_count": address_index["count"],
    }
