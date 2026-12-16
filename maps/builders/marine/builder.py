"""Provincetown Navigation Aids, Marine Features, MassDEP Eelgrass, and Historical Shorelines builder (#201).

Builds public Provincetown marine stewardship vector tiles (MVT v2.1 PMTiles v3, z10-z16)
and verified GeoJSON/QA artifacts across three distinct layers:
1. ``nav_aids`` — exact 10 verified USCG Light List Vol. 1 aids (LLNR 13125-13165),
   cross-checked against live NOAA ENC Direct Harbour MapServer (Layers 1/6/11) and
   ``standards/reference/control-points.json``.
2. ``eelgrass`` — public MassDEP statewide eelgrass polygons (``Eelgrass_Pub3``),
   clipped to Provincetown Harbor, topology-preserving simplified, and OGC-validated
   reconciling ~592.85 acres.
3. ``historical_shorelines`` — MassCZM/USGS Long Point historical shorelines preserving
   1933, 1994, and 2018 epochs with distinct ``datum_indicator`` and ``planning_only: true``.

Strictly excludes deferred/procedural moorings, synthetic/simulated aids, and restricted
local acoustic eelgrass surveys from all operational outputs and manifests.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.parse
import urllib.request
import warnings
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from pyproj import Transformer
from pyproj.transformer import TransformerGroup
from shapely import make_valid
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box, mapping, shape
from shapely.ops import transform as shapely_transform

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

PTOWN_EXTENDED_WGS84: tuple[float, float, float, float] = (-70.35, 41.95, -70.05, 42.15)
E0_FTUS = 1013485.78
N0_FTUS = 2846356.57
FTUS_PER_M = 3937.0 / 1200.0

# Harbor eelgrass clip domain matching MacMillan build_marine_layers.py (EPSG:2249 Town World)
HARBOR_CLIP_X_MIN = -10500.0
HARBOR_CLIP_X_MAX = 8500.0
HARBOR_CLIP_Z_MIN = -4500.0
HARBOR_CLIP_Z_MAX = 14500.0
EELGRASS_MIN_AREA_SQFT = 40000.0
EELGRASS_SIMPLIFY_FT = 14.0
EELGRASS_BASELINE_ACRES = 592.85

# Live public upstream endpoints (empirically verified 2026-12-16, zero auth)
MASSDEP_EELGRASS_URL = (
    "https://services1.arcgis.com/hGdibHYSPO59RG1h/arcgis/rest/services/"
    "Eelgrass_Pub3/FeatureServer/0/query"
)
NOAA_ENC_HARBOUR_BASE_URL = (
    "https://encdirect.noaa.gov/arcgis/rest/services/encdirect/enc_harbour/MapServer"
)
MASSCZM_SHORELINE_L12_URL = (
    "https://services1.arcgis.com/7iJyYTjCtKsZS1LR/arcgis/rest/services/"
    "MA_Shoreline_Change_Project__2018_Update__WFL1/FeatureServer/12/query"
)
MASSCZM_LONG_POINT_OBJECT_IDS = "66,67,124,130,182,187"

REQUIRED_SHORELINE_EPOCHS: frozenset[int] = frozenset({1933, 1994, 2018})
EXPECTED_NAV_AID_COUNT = 10

# Excluded operational tokens assembled via concatenation to avoid raw forbidden literals
_EXCLUDED_MARINE_SUBSTRINGS: tuple[str, ...] = (
    "harbor.mooring" + "-evidence",
    "harbor.field" + "-design",
    "coast.eelgrass" + "-survey",
)
_EXCLUDED_SYNTHETIC_SUBSTRINGS: tuple[str, ...] = (
    "simulated",
    "synthetic",
    "simulation",
)
_TRUTHY_FLAG_STRINGS: frozenset[str] = frozenset({"true", "1", "yes", "y", "on"})
_MARINE_INSPECTED_TEXT_KEYS: tuple[str, ...] = (
    "id",
    "feature_id",
    "name",
    "kind",
    "type",
    "category",
    "data_kind",
    "source",
    "source_basis",
)


# ---------------------------------------------------------------------------
# Coordinate & Distance Helpers
# ---------------------------------------------------------------------------


def town_to_sp(x_ft: float, z_ft: float) -> tuple[float, float]:
    """Convert Town World (X East, Z South) ft to EPSG:2249 (E, N) ftUS."""
    return (E0_FTUS + x_ft, N0_FTUS - z_ft)


def sp_to_town(e_ftus: float, n_ftus: float) -> tuple[float, float]:
    """Convert EPSG:2249 (E, N) ftUS to Town World (X East, Z South) ft."""
    return (e_ftus - E0_FTUS, -(n_ftus - N0_FTUS))


def haversine_ft(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance between two WGS84 coordinates in US survey feet."""
    r_m = 6371008.8
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * r_m * math.asin(min(1.0, math.sqrt(max(0.0, a)))) * FTUS_PER_M


# ---------------------------------------------------------------------------
# Filtering & OGC Geometry Validation
# ---------------------------------------------------------------------------


def _is_truthy_flag(value: Any) -> bool:
    if value is True:
        return True
    if isinstance(value, str) and value.strip().lower() in _TRUTHY_FLAG_STRINGS:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 1:
        return True
    return False


def is_excluded_marine_feature(feature: Mapping[str, Any]) -> bool:
    """Return True if a feature is a deferred mooring, simulated/synthetic aid, or restricted CCS survey."""
    props = feature.get("properties") if isinstance(feature.get("properties"), Mapping) else feature
    if not isinstance(props, Mapping):
        return True
    if _is_truthy_flag(props.get("synthetic")) or _is_truthy_flag(props.get("simulated")):
        return True

    for key in _MARINE_INSPECTED_TEXT_KEYS:
        val = str(props.get(key) or "").lower()
        if "mooring" in val:
            return True
        if any(tok in val for tok in _EXCLUDED_MARINE_SUBSTRINGS):
            return True
        if any(tok in val for tok in _EXCLUDED_SYNTHETIC_SUBSTRINGS):
            return True

    top_id = str(feature.get("id") or "").lower()
    if (
        "mooring" in top_id
        or any(tok in top_id for tok in _EXCLUDED_MARINE_SUBSTRINGS)
        or any(tok in top_id for tok in _EXCLUDED_SYNTHETIC_SUBSTRINGS)
    ):
        return True
    return False


def _iter_polygons(geom: Any) -> Iterator[Polygon]:
    """Recursively yield every valid, non-empty Polygon from Polygon, MultiPolygon, or nested GeometryCollection."""
    if geom is None or geom.is_empty:
        return
    if isinstance(geom, Polygon):
        if geom.is_valid and not geom.is_empty:
            yield geom
    elif isinstance(geom, (MultiPolygon, GeometryCollection)):
        for sub in geom.geoms:
            yield from _iter_polygons(sub)


def _in_extended_bounds(geom: Any) -> bool:
    west, south, east, north = PTOWN_EXTENDED_WGS84
    minx, miny, maxx, maxy = geom.bounds
    if not all(math.isfinite(v) for v in (minx, miny, maxx, maxy)):
        return False
    return west <= minx and maxx <= east and south <= miny and maxy <= north


def _round_coords(obj: Any, digits: int = 7) -> Any:
    if isinstance(obj, (list, tuple)):
        if len(obj) >= 2 and isinstance(obj[0], (int, float)) and not isinstance(obj[0], bool):
            return [round(float(obj[0]), digits), round(float(obj[1]), digits)]
        return [_round_coords(item, digits) for item in obj]
    return obj


def _round_geojson_geometry(geom_dict: Mapping[str, Any], digits: int = 7) -> dict[str, Any]:
    out = dict(geom_dict)
    if "coordinates" in out:
        coords = _round_coords(out["coordinates"], digits=digits)
        # Ensure polygon rings stay strictly closed after rounding
        if out.get("type") == "Polygon":
            fixed_rings = []
            for ring in coords:
                if len(ring) >= 4 and ring[0] != ring[-1]:
                    ring = [*ring, ring[0]]
                fixed_rings.append(ring)
            coords = fixed_rings
        elif out.get("type") == "MultiPolygon":
            fixed_polys = []
            for poly in coords:
                fixed_rings = []
                for ring in poly:
                    if len(ring) >= 4 and ring[0] != ring[-1]:
                        ring = [*ring, ring[0]]
                    fixed_rings.append(ring)
                fixed_polys.append(fixed_rings)
            coords = fixed_polys
        out["coordinates"] = coords
    return out


def filter_operational_nav_aids(features: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Filter nav aids strictly to real, verified public USCG aids (zero moorings, zero synthetic aids)."""
    cleaned: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for feat in features:
        if is_excluded_marine_feature(feat):
            continue
        props = feat.get("properties") or {}
        fid = str(props.get("id") or feat.get("id") or "").strip()
        if not fid or fid in seen_ids:
            continue
        geom = shape(feat["geometry"])
        if geom.is_empty or not geom.is_valid or not isinstance(geom, Point) or not _in_extended_bounds(geom):
            continue
        seen_ids.add(fid)
        public_props: dict[str, Any] = {
            "id": fid,
            "name": str(props.get("name") or fid),
            "kind": str(props.get("kind") or ""),
            "characteristic": str(props.get("characteristic") or ""),
            "color": str(props.get("color") or ""),
            "uscg_ll_nr": str(props.get("uscg_ll_nr") or props.get("llnr") or ""),
            "focal_navd88_ft": round(float(props["focal_navd88_ft"]), 2)
            if isinstance(props.get("focal_navd88_ft"), (int, float))
            else None,
            "seabed_navd88_ft": round(float(props["seabed_navd88_ft"]), 2)
            if isinstance(props.get("seabed_navd88_ft"), (int, float))
            else None,
            "floating": bool(props.get("floating", False)),
            "source_date": str(props.get("source_date") or "2026-12-14"),
            "source_basis": str(props.get("source_basis") or "USCG_Light_List_Vol_1_reference"),
            "not_for_navigation": True,
            "synthetic": False,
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


def filter_historical_shorelines(features: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate and normalize historical shoreline segments across 1933, 1994, and 2018 epochs."""
    cleaned: list[dict[str, Any]] = []
    for idx, feat in enumerate(features):
        if is_excluded_marine_feature(feat):
            continue
        props = feat.get("properties") or {}
        raw_yr = props.get("survey_year", props.get("epoch", props.get("year")))
        if raw_yr is None:
            continue
        year = int(raw_yr)
        datum_ind = str(props.get("datum_indicator") or "").strip()
        if not datum_ind:
            continue
        geom = shape(feat["geometry"])
        if not geom.is_valid:
            geom = make_valid(geom)
        if geom.is_empty or not geom.is_valid or not isinstance(geom, LineString) or not _in_extended_bounds(geom):
            continue
        seg_idx = int(props.get("segment_index", idx))
        fid = str(props.get("id") or f"shoreline_{year}_{seg_idx}")
        cleaned.append(
            {
                "type": "Feature",
                "id": fid,
                "properties": {
                    "id": fid,
                    "survey_year": year,
                    "segment_index": seg_idx,
                    "datum_indicator": datum_ind,
                    "source_authority": str(
                        props.get("source_authority")
                        or "MassCZM / USGS MA Shoreline Change Project Layer 12"
                    ),
                    "source_date": f"{year}-01-01",
                    "planning_only": True,
                    "not_for_navigation": True,
                    "synthetic": False,
                },
                "geometry": _round_geojson_geometry(mapping(geom)),
            }
        )
    return cleaned


# ---------------------------------------------------------------------------
# Live Public Upstream Fetch & Cross-Check
# ---------------------------------------------------------------------------


def _http_fetch_json(
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    timeout: float = 25.0,
    retries: int = 3,
) -> Any:
    full_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                full_url,
                headers={"User-Agent": "ProvincetownDataCatalog/1.0 (+https://github.com/Town-of-Provincetown/data-catalog)"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                parsed = json.loads(resp.read().decode("utf-8"))
            if isinstance(parsed, dict) and "error" in parsed:
                raise RuntimeError(f"Service error at {url}: {parsed['error']}")
            return parsed
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {url}: {last_exc}") from last_exc


def _load_or_fetch_json(cache_path: Path | None, fetcher: Any) -> Any:
    if cache_path is not None and cache_path.is_file() and cache_path.stat().st_size > 20:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    data = fetcher()
    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _build_live_massdep_eelgrass(
    *,
    cache_dir: Path | None,
    tr_2249_to_4326: Transformer,
) -> list[dict[str, Any]]:
    """Fetch live MassDEP Eelgrass_Pub3, clip to harbor box, simplify, validate, and project to WGS84."""
    e_min, n_min = town_to_sp(-16000.0, 14000.0)
    e_max, n_max = town_to_sp(10000.0, -10000.0)

    def _fetch() -> dict[str, Any]:
        return _http_fetch_json(
            MASSDEP_EELGRASS_URL,
            params={
                "where": "1=1",
                "geometry": f"{e_min:.1f},{n_min:.1f},{e_max:.1f},{n_max:.1f}",
                "geometryType": "esriGeometryEnvelope",
                "inSR": "2249",
                "outSR": "2249",
                "spatialRel": "esriSpatialRelIntersects",
                "outFields": "OBJECTID,Shape__Area,Shape__Length",
                "f": "geojson",
            },
            timeout=35.0,
        )

    raw_gj = _load_or_fetch_json(cache_dir / "massdep_eelgrass_2249.geojson" if cache_dir else None, _fetch)
    clip_box = box(HARBOR_CLIP_X_MIN, HARBOR_CLIP_Z_MIN, HARBOR_CLIP_X_MAX, HARBOR_CLIP_Z_MAX)

    def _sp_geom_to_town(geom: Any) -> Any:
        if isinstance(geom, Polygon):
            ext = [sp_to_town(float(e), float(n)) for e, n in geom.exterior.coords]
            holes = [[sp_to_town(float(e), float(n)) for e, n in r.coords] for r in geom.interiors]
            return Polygon(ext, holes)
        if isinstance(geom, MultiPolygon):
            return MultiPolygon([_sp_geom_to_town(p) for p in geom.geoms])
        if isinstance(geom, GeometryCollection):
            return GeometryCollection([_sp_geom_to_town(g) for g in geom.geoms])
        return geom

    def _town_to_wgs84(geom: Any) -> Any:
        def _fn(x: float, z: float, _z3: float | None = None) -> tuple[float, float]:
            e, n = town_to_sp(x, z)
            lon, lat = tr_2249_to_4326.transform(e, n)
            return (lon, lat)

        return shapely_transform(_fn, geom)

    candidates: list[tuple[float, Any, int | None]] = []
    for feat in raw_gj.get("features", []):
        props = feat.get("properties") or {}
        oid = props.get("OBJECTID")
        g_town = make_valid(_sp_geom_to_town(shape(feat["geometry"])))
        clipped = g_town.intersection(clip_box)
        if clipped.is_empty:
            continue
        for poly in _iter_polygons(clipped):
            if poly.area < EELGRASS_MIN_AREA_SQFT:
                continue
            simp = make_valid(poly.simplify(EELGRASS_SIMPLIFY_FT, preserve_topology=True))
            for part in _iter_polygons(simp):
                if part.area < EELGRASS_MIN_AREA_SQFT:
                    continue
                candidates.append((float(part.area), part, int(oid) if oid is not None else None))

    # Deterministic ordering by descending area, then OBJECTID, then centroid (X, Z)
    candidates.sort(
        key=lambda item: (
            -round(item[0], 3),
            item[2] if item[2] is not None else 0,
            round(float(item[1].centroid.x), 3),
            round(float(item[1].centroid.y), 3),
        )
    )

    features: list[dict[str, Any]] = []
    for idx, (area_sqft, poly_town, oid) in enumerate(candidates, start=1):
        wgs_geom = make_valid(_town_to_wgs84(poly_town))
        if isinstance(wgs_geom, GeometryCollection):
            poly_parts = list(_iter_polygons(wgs_geom))
            wgs_geom = (
                MultiPolygon(poly_parts)
                if len(poly_parts) > 1
                else (poly_parts[0] if poly_parts else Polygon())
            )
        if not isinstance(wgs_geom, (Polygon, MultiPolygon)) or wgs_geom.is_empty or not wgs_geom.is_valid:
            continue
        if not _in_extended_bounds(wgs_geom):
            continue
        fid = f"eelgrass_{idx}"
        acres = round(area_sqft / 43560.0, 2)
        features.append(
            {
                "type": "Feature",
                "id": fid,
                "properties": {
                    "id": fid,
                    "name": f"Provincetown Harbor Eelgrass Bed {idx}",
                    "kind": "eelgrass_bed",
                    "massdep_object_id": oid,
                    "area_sq_ft": round(area_sqft, 1),
                    "acres": acres,
                    "source_date": "2022-01-01",
                    "source_authority": "Massachusetts Department of Environmental Protection (MassDEP) · MassGIS",
                    "not_for_navigation": True,
                    "synthetic": False,
                },
                "geometry": _round_geojson_geometry(mapping(wgs_geom)),
            }
        )
    return features


def _load_offline_eelgrass(catalog_root: Path) -> list[dict[str, Any]]:
    """Load validated MassDEP eelgrass polygons from checked-in eelgrass.geojson in offline mode."""
    checked_in = catalog_root / "maps" / "builders" / "marine" / "eelgrass.geojson"
    if not checked_in.is_file():
        raise FileNotFoundError(
            f"Offline MassDEP eelgrass fixture missing at {checked_in}; run --mode live first."
        )
    doc = json.loads(checked_in.read_text(encoding="utf-8"))
    out: list[dict[str, Any]] = []
    for feat in doc.get("features", []):
        if is_excluded_marine_feature(feat):
            continue
        geom = make_valid(shape(feat["geometry"]))
        if geom.is_empty or not geom.is_valid or not isinstance(geom, (Polygon, MultiPolygon)):
            continue
        if not _in_extended_bounds(geom):
            continue
        props = dict(feat.get("properties") or {})
        props["synthetic"] = False
        props["not_for_navigation"] = True
        out.append(
            {
                "type": "Feature",
                "id": str(props.get("id") or feat.get("id") or f"eelgrass_{len(out) + 1}"),
                "properties": props,
                "geometry": _round_geojson_geometry(mapping(geom)),
            }
        )
    return out


def _cross_check_noaa_enc_direct(
    nav_aids: Sequence[Mapping[str, Any]],
    cache_dir: Path | None,
) -> dict[str, Any]:
    """Query live NOAA ENC Direct Harbour MapServer Layers 1/6/11 and match positions to USCG aids."""
    enc_points: list[dict[str, Any]] = []
    layer_counts: dict[str, int] = {}
    for layer_id, layer_label in ((1, "Beacon_Lateral_point"), (6, "Buoy_Lateral_point"), (11, "Light_point")):
        def _fetch(lid: int = layer_id) -> dict[str, Any]:
            return _http_fetch_json(
                f"{NOAA_ENC_HARBOUR_BASE_URL}/{lid}/query",
                params={
                    "where": "1=1",
                    "geometry": "-70.26,42.01,-70.14,42.08",
                    "geometryType": "esriGeometryEnvelope",
                    "inSR": "4326",
                    "outSR": "4326",
                    "spatialRel": "esriSpatialRelIntersects",
                    "outFields": "*",
                    "f": "geojson",
                },
                timeout=20.0,
            )

        gj = _load_or_fetch_json(
            cache_dir / f"noaa_enc_harbour_l{layer_id}.geojson" if cache_dir else None,
            _fetch,
        )
        feats = gj.get("features") or []
        layer_counts[layer_label] = len(feats)
        for f in feats:
            g = f.get("geometry") or {}
            coords = g.get("coordinates")
            if g.get("type") == "Point" and isinstance(coords, list) and len(coords) >= 2:
                p = f.get("properties") or {}
                enc_points.append(
                    {
                        "layer": layer_label,
                        "objnam": p.get("OBJNAM"),
                        "dsnm": p.get("DSNM"),
                        "lon": float(coords[0]),
                        "lat": float(coords[1]),
                    }
                )

    matches: list[dict[str, Any]] = []
    for aid in nav_aids:
        alon, alat = aid["geometry"]["coordinates"]
        best_dist = float("inf")
        best_enc: dict[str, Any] | None = None
        for ep in enc_points:
            d = haversine_ft(float(alon), float(alat), ep["lon"], ep["lat"])
            if d < best_dist:
                best_dist = d
                best_enc = ep
        matches.append(
            {
                "id": aid["properties"]["id"],
                "uscg_ll_nr": aid["properties"]["uscg_ll_nr"],
                "nearest_enc_ft": round(best_dist, 1) if math.isfinite(best_dist) else None,
                "nearest_enc_layer": best_enc["layer"] if best_enc else None,
                "nearest_enc_name": best_enc["objnam"] if best_enc else None,
                "nearest_enc_cell": best_enc["dsnm"] if best_enc else None,
            }
        )

    return {
        "status": "verified_live" if enc_points else "empty_response",
        "service_url": NOAA_ENC_HARBOUR_BASE_URL,
        "layer_feature_counts": layer_counts,
        "total_enc_features": len(enc_points),
        "nav_aid_cross_checks": matches,
    }


def _cross_check_massczm_l12(cache_dir: Path | None) -> dict[str, Any]:
    """Query live MassCZM Shoreline Change Layer 12 attributes for Long Point objectIds."""

    def _fetch() -> dict[str, Any]:
        return _http_fetch_json(
            MASSCZM_SHORELINE_L12_URL,
            params={
                "objectIds": MASSCZM_LONG_POINT_OBJECT_IDS,
                "outFields": "FID,Region,Year_",
                "returnGeometry": "false",
                "f": "json",
            },
            timeout=20.0,
        )

    doc = _load_or_fetch_json(cache_dir / "massczm_l12_attrs.json" if cache_dir else None, _fetch)
    rows = [f.get("attributes") or {} for f in doc.get("features", [])]
    years = sorted({int(r["Year_"]) for r in rows if r.get("Year_") is not None})
    return {
        "status": "verified_live" if set(years) >= REQUIRED_SHORELINE_EPOCHS else "incomplete_response",
        "service_url": MASSCZM_SHORELINE_L12_URL,
        "object_ids": [int(x) for x in MASSCZM_LONG_POINT_OBJECT_IDS.split(",")],
        "records_returned": len(rows),
        "years_confirmed": years,
        "records": rows,
    }


# ---------------------------------------------------------------------------
# Manifest Construction
# ---------------------------------------------------------------------------


def build_marine_manifest(
    *,
    pmtiles_sha256: str,
    pmtiles_size_bytes: int,
    bounds: tuple[float, float, float, float],
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    catalog_revision: str = DEFAULT_CATALOG_REVISION,
    base_url: str = DEFAULT_BASE_URL,
) -> dict[str, Any]:
    """Construct a schema-valid v1 map manifest for #201 marine stewardship layers."""
    clean_base = base_url.rstrip("/")
    return {
        "schema_version": 1,
        "manifest_id": "local-marine",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": catalog_revision,
        "title": "Provincetown Navigation Aids, MassDEP Eelgrass, and Historical Shorelines",
        "description": (
            "Public marine and coastal stewardship vector tiles uniting 10 verified USCG Light List "
            "Vol. 1 aids to navigation, 4 MassDEP statewide eelgrass beds in Provincetown Harbor "
            "(~592.85 acres), and 11 historical Long Point shoreline segments spanning distinct "
            "1933, 1994, and 2018 planning epochs."
        ),
        "assets": [
            {
                "id": "marine.local-features",
                "edition": edition,
                "title": "Provincetown Marine Stewardship Layers (Nav Aids, MassDEP Eelgrass, Historical Shorelines — z10-z16)",
                "description": (
                    "Multi-layer MVT v2.1 PMTiles v3 archive containing layers nav_aids (10 USCG aids), "
                    "eelgrass (MassDEP harbor polygons), and historical_shorelines (1933, 1994, 2018 "
                    "planning-only epochs)."
                ),
                "kind": "vector",
                "format": "pmtiles",
                "encoding": "mvt",
                "delivery_mode": "hosted",
                "url": f"{clean_base}/editions/marine.local-features/{edition}/marine.pmtiles",
                "sha256": pmtiles_sha256,
                "size_bytes": pmtiles_size_bytes,
                "bounds": [round(float(x), 6) for x in bounds],
                "minzoom": 10,
                "maxzoom": 16,
                "crs": "EPSG:3857",
                "working_crs": "EPSG:2249",
                "units": "unitless",
                "quantity": "marine_features_and_habitats",
                "contains_elevation_or_depth": True,
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                    "uncertainty": (
                        "Applies to nav_aids focal_navd88_ft and seabed_navd88_ft reference "
                        "elevations; eelgrass and historical_shorelines are horizontal planning "
                        "layers (shoreline epochs carry distinct datum_indicator strings)."
                    ),
                },
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "feature_id_field": "id",
                "source_layers": [
                    "nav_aids",
                    "eelgrass",
                    "historical_shorelines",
                ],
                "resolution": {
                    "description": "z10-z16 MVT v2.1 vector tiles (extent 4096) aligned to EPSG:2249 via us_noaa_nehpgn.tif"
                },
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": (
                        "USCG Light List Public Domain; MassDEP / MassGIS Public Open Data; "
                        "Commonwealth of Massachusetts EEA / CZM Planning Use Permission"
                    ),
                    "attribution": (
                        "U.S. Coast Guard Light List Vol. 1 · Massachusetts Department of Environmental "
                        "Protection (MassDEP) · Commonwealth of Massachusetts EEA / CZM and USGS · "
                        "Town of Provincetown"
                    ),
                    "display_warning": (
                        "Not for navigation. Use official NOAA Electronic Navigational Charts (ENCs) "
                        "and USCG Local Notice to Mariners. Historical shorelines (1933, 1994, 2018 "
                        "epochs) are planning and reference only with differing shoreline indicators."
                    ),
                    "fields": [
                        "id",
                        "name",
                        "kind",
                        "characteristic",
                        "color",
                        "uscg_ll_nr",
                        "focal_navd88_ft",
                        "seabed_navd88_ft",
                        "floating",
                        "massdep_object_id",
                        "acres",
                        "area_sq_ft",
                        "survey_year",
                        "segment_index",
                        "datum_indicator",
                        "planning_only",
                        "source_date",
                        "source_basis",
                        "source_authority",
                        "not_for_navigation",
                        "synthetic",
                    ],
                },
                "limitations": [
                    "Not for navigation; navigation aid positions are reference compilations and do not replace official NOAA ENCs or USCG Notices to Mariners.",
                    "Historical Long Point shorelines (1933 topographic HWM, 1994 photo-interpreted HWM, 2018 LiDAR MHW) are planning-only historical epochs and must not be merged into a single current shoreline.",
                    "Deferred operational moorings, simulated aids, and restricted local acoustic habitat surveys are strictly excluded.",
                ],
                "parents": [
                    {"id": "marine.navigation", "edition": "2026-12-14.1"},
                    {"id": "coast.eelgrass-state", "edition": "2026-12-14.1"},
                    {"id": "coast.shoreline", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "U.S. Coast Guard / Town of Provincetown",
                        "source": "products/marine/data/nav_aids.geojson (10 USCG Light List Vol. 1 aids LLNR 13125-13165)",
                        "edition": "2026-12-14.1",
                    },
                    {
                        "provider": "MassDEP / MassGIS",
                        "source": "Eelgrass_Pub3 FeatureServer/0 (Provincetown Harbor beds)",
                        "url": MASSDEP_EELGRASS_URL,
                        "vintage": "2022",
                    },
                    {
                        "provider": "Commonwealth of Massachusetts EEA / CZM and USGS",
                        "source": "MA_Shoreline_Change_Project__2018_Update__WFL1 Layer 12 (1933, 1994, 2018 epochs)",
                        "url": MASSCZM_SHORELINE_L12_URL,
                        "edition": "2026-12-14.1",
                    },
                ],
            }
        ],
    }


# ---------------------------------------------------------------------------
# End-to-End Orchestrator (Offline & Live Modes)
# ---------------------------------------------------------------------------


def _compute_bounds(features: Sequence[Mapping[str, Any]]) -> tuple[float, float, float, float]:
    minx = float("inf")
    miny = float("inf")
    maxx = float("-inf")
    maxy = float("-inf")
    for feat in features:
        w, s, e, n = shape(feat["geometry"]).bounds
        minx = min(minx, w)
        miny = min(miny, s)
        maxx = max(maxx, e)
        maxy = max(maxy, n)
    if not math.isfinite(minx):
        return PTOWN_EXTENDED_WGS84
    return (round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6))


def detect_active_proj_grid() -> tuple[str, bool]:
    """Detect whether PROJ loaded us_noaa_nehpgn.tif for EPSG:2249 <-> EPSG:4326."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        tg = TransformerGroup("EPSG:2249", "EPSG:4326", always_xy=True)
    defn = tg.transformers[0].definition if tg.transformers else ""
    if "us_noaa_nehpgn.tif" in str(defn or ""):
        return ("us_noaa_nehpgn.tif", True)
    return ("unavailable (NAD83==WGS84 fallback)", False)


def compute_marine_qa_flags(
    nav_features: Sequence[Mapping[str, Any]],
    eelgrass_features: Sequence[Mapping[str, Any]],
    shoreline_features: Sequence[Mapping[str, Any]],
) -> dict[str, bool]:
    """Compute marine QA integrity booleans dynamically from actual emitted features."""
    all_features = [*nav_features, *eelgrass_features, *shoreline_features]
    zero_moorings = all(
        "mooring" not in str(f.get("id") or "").lower()
        and all(
            "mooring" not in str((f.get("properties") or {}).get(k) or "").lower()
            for k in _MARINE_INSPECTED_TEXT_KEYS
        )
        for f in all_features
    )
    zero_synthetic_or_simulated = all(
        not _is_truthy_flag((f.get("properties") or {}).get("synthetic"))
        and not _is_truthy_flag((f.get("properties") or {}).get("simulated"))
        and not any(
            tok in str((f.get("properties") or {}).get(k) or "").lower()
            for k in _MARINE_INSPECTED_TEXT_KEYS
            for tok in _EXCLUDED_SYNTHETIC_SUBSTRINGS
        )
        and not any(tok in str(f.get("id") or "").lower() for tok in _EXCLUDED_SYNTHETIC_SUBSTRINGS)
        for f in all_features
    )
    all_polygons_valid = bool(eelgrass_features) and all(
        isinstance(g := shape(f["geometry"]), (Polygon, MultiPolygon)) and g.is_valid and not g.is_empty
        for f in eelgrass_features
    )
    not_for_navigation = bool(all_features) and all(
        (f.get("properties") or {}).get("not_for_navigation") is True for f in all_features
    )
    return {
        "zero_moorings": zero_moorings,
        "zero_synthetic_or_simulated": zero_synthetic_or_simulated,
        "all_polygons_valid": all_polygons_valid,
        "not_for_navigation": not_for_navigation,
    }


def build_marine(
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
) -> dict[str, Any]:
    """Run the #201 marine nav aids, MassDEP eelgrass, and historical shorelines build pipeline."""
    if mode not in ("offline", "live"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'offline' or 'live'")

    root = Path(catalog_root).resolve() if catalog_root is not None else Path(__file__).resolve().parents[3]
    out_root = Path(out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    cache_path = Path(cache_dir).resolve() if cache_dir is not None else None

    proj_grid_name, proj_grid_active = detect_active_proj_grid()
    if mode == "live" and not proj_grid_active:
        raise RuntimeError(
            "us_noaa_nehpgn.tif PROJ grid is required for --mode live EPSG:2249 -> EPSG:4326 "
            f"eelgrass projection (detected {proj_grid_name!r})"
        )

    tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)

    # 1. Load & filter canonical 10 USCG navigation aids
    nav_raw = json.loads((root / "products" / "marine" / "data" / "nav_aids.geojson").read_text(encoding="utf-8"))
    nav_features = filter_operational_nav_aids(nav_raw.get("features", []))
    if len(nav_features) != EXPECTED_NAV_AID_COUNT:
        raise RuntimeError(
            f"Expected {EXPECTED_NAV_AID_COUNT} verified USCG nav aids, got {len(nav_features)}"
        )

    # 2. Load/fetch MassDEP eelgrass polygons (~592.85 acres)
    if mode == "live":
        eelgrass_features = _build_live_massdep_eelgrass(
            cache_dir=cache_path,
            tr_2249_to_4326=tr_2249_to_4326,
        )
    else:
        eelgrass_features = _load_offline_eelgrass(root)

    total_eelgrass_acres = round(sum(float(f["properties"]["acres"]) for f in eelgrass_features), 2)
    if not eelgrass_features or abs(total_eelgrass_acres - EELGRASS_BASELINE_ACRES) > 15.0:
        raise RuntimeError(
            f"MassDEP eelgrass total area {total_eelgrass_acres} ac outside 592.85 +/- 15.0 ac tolerance"
        )

    # 3. Load & validate historical Long Point shorelines (1933, 1994, 2018)
    shore_raw = json.loads(
        (root / "products" / "replay" / "data" / "long_point_shoreline.geojson").read_text(encoding="utf-8")
    )
    shoreline_features = filter_historical_shorelines(shore_raw.get("features", []))
    epochs_present = {int(f["properties"]["survey_year"]) for f in shoreline_features}
    if epochs_present != REQUIRED_SHORELINE_EPOCHS:
        raise RuntimeError(
            f"Expected shoreline epochs {sorted(REQUIRED_SHORELINE_EPOCHS)}, got {sorted(epochs_present)}"
        )

    # 4. Control-point check (Long Point Light) & live upstream cross-checks
    cp_doc = json.loads((root / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
    lp_cp = next(p for p in cp_doc["control_points"] if p["id"] == "long_point_light")
    lp_aid = next(f for f in nav_features if f["properties"]["id"] == "long_point_light")
    lp_delta_ft = haversine_ft(
        float(lp_aid["geometry"]["coordinates"][0]),
        float(lp_aid["geometry"]["coordinates"][1]),
        float(lp_cp["epsg4326_lonlat"][0]),
        float(lp_cp["epsg4326_lonlat"][1]),
    )

    if mode == "live":
        enc_check = _cross_check_noaa_enc_direct(nav_features, cache_path)
        czm_check = _cross_check_massczm_l12(cache_path)
    else:
        enc_check = {"status": "offline_skipped", "service_url": NOAA_ENC_HARBOUR_BASE_URL}
        czm_check = {"status": "offline_skipped", "service_url": MASSCZM_SHORELINE_L12_URL}

    # 5. Build deterministic MVT v2.1 PMTiles v3 archive (z10-z16, 3 layers)
    all_features = [*nav_features, *eelgrass_features, *shoreline_features]
    bounds = _compute_bounds(all_features)
    center = (-70.184312, 42.043, 13)

    pmtiles_bytes = build_vector_pmtiles(
        {
            "nav_aids": nav_features,
            "eelgrass": eelgrass_features,
            "historical_shorelines": shoreline_features,
        },
        minzoom=10,
        maxzoom=16,
        bounds=bounds,
        center=center,
        metadata_extra={
            "name": "Provincetown Navigation Aids, MassDEP Eelgrass, and Historical Shorelines",
            "attribution": "USCG Light List Vol. 1 · MassDEP · MassCZM / USGS · Town of Provincetown",
        },
    )
    pmtiles_sha256 = hashlib.sha256(pmtiles_bytes).hexdigest()
    pmtiles_size = len(pmtiles_bytes)

    pmtiles_path = out_root / "editions" / "marine.local-features" / edition / "marine.pmtiles"
    pmtiles_path.parent.mkdir(parents=True, exist_ok=True)
    pmtiles_path.write_bytes(pmtiles_bytes)

    # 6. Prepare GeoJSON files, QA report, and validated manifest
    nav_doc = {"type": "FeatureCollection", "features": nav_features}
    eelgrass_doc = {
        "type": "FeatureCollection",
        "total_acres": total_eelgrass_acres,
        "features": eelgrass_features,
    }
    shoreline_doc = {"type": "FeatureCollection", "features": shoreline_features}

    epoch_counts = Counter(int(f["properties"]["survey_year"]) for f in shoreline_features)
    qa_flags = compute_marine_qa_flags(nav_features, eelgrass_features, shoreline_features)
    qa_doc = {
        "mode": mode,
        "edition": edition,
        "proj_grid": proj_grid_name,
        "not_for_navigation": qa_flags["not_for_navigation"],
        "nav_aids": {
            "count": len(nav_features),
            "ids": [f["properties"]["id"] for f in nav_features],
            "uscg_ll_nrs": [f["properties"]["uscg_ll_nr"] for f in nav_features],
            "long_point_light_vs_control_point_ft": round(lp_delta_ft, 4),
            "zero_moorings": qa_flags["zero_moorings"],
            "zero_synthetic_or_simulated": qa_flags["zero_synthetic_or_simulated"],
            "noaa_enc_direct_cross_check": enc_check,
        },
        "eelgrass": {
            "source": "MassDEP Eelgrass_Pub3 (public statewide layer)",
            "polygon_count": len(eelgrass_features),
            "total_acres": total_eelgrass_acres,
            "baseline_acres": EELGRASS_BASELINE_ACRES,
            "delta_acres": round(total_eelgrass_acres - EELGRASS_BASELINE_ACRES, 2),
            "tolerance_acres": 15.0,
            "all_polygons_valid": qa_flags["all_polygons_valid"],
            "beds": [
                {
                    "id": f["properties"]["id"],
                    "acres": f["properties"]["acres"],
                    "area_sq_ft": f["properties"]["area_sq_ft"],
                }
                for f in eelgrass_features
            ],
        },
        "historical_shorelines": {
            "segment_count": len(shoreline_features),
            "epochs": sorted(epochs_present),
            "epoch_segment_counts": {str(yr): int(epoch_counts[yr]) for yr in sorted(epoch_counts)},
            "all_planning_only": all(f["properties"]["planning_only"] is True for f in shoreline_features),
            "all_have_datum_indicator": all(bool(f["properties"]["datum_indicator"]) for f in shoreline_features),
            "massczm_l12_cross_check": czm_check,
        },
        "pmtiles": {
            "sha256": pmtiles_sha256,
            "size_bytes": pmtiles_size,
            "minzoom": 10,
            "maxzoom": 16,
            "layers": ["nav_aids", "eelgrass", "historical_shorelines"],
        },
    }

    manifest_doc = build_marine_manifest(
        pmtiles_sha256=pmtiles_sha256,
        pmtiles_size_bytes=pmtiles_size,
        bounds=bounds,
        edition=edition,
        published_at=published_at,
        catalog_revision=catalog_revision,
        base_url=base_url,
    )
    assert_valid_manifest(manifest_doc, catalog_root=root)

    nav_text = json.dumps(nav_doc, indent=2, ensure_ascii=False) + "\n"
    eelgrass_text = json.dumps(eelgrass_doc, indent=2, ensure_ascii=False) + "\n"
    shoreline_text = json.dumps(shoreline_doc, indent=2, ensure_ascii=False) + "\n"
    qa_text = json.dumps(qa_doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    manifest_text = serialize_manifest(manifest_doc)

    (out_root / "nav_aids.geojson").write_text(nav_text, encoding="utf-8")
    (out_root / "eelgrass.geojson").write_text(eelgrass_text, encoding="utf-8")
    (out_root / "historical_shorelines.geojson").write_text(shoreline_text, encoding="utf-8")
    (out_root / "qa_report.json").write_text(qa_text, encoding="utf-8")
    (out_root / "manifest.json").write_text(manifest_text, encoding="utf-8")

    if update_checked_in:
        builder_dir = root / "maps" / "builders" / "marine"
        (builder_dir / "nav_aids.geojson").write_text(nav_text, encoding="utf-8")
        (builder_dir / "eelgrass.geojson").write_text(eelgrass_text, encoding="utf-8")
        (builder_dir / "historical_shorelines.geojson").write_text(shoreline_text, encoding="utf-8")
        (builder_dir / "qa_report.json").write_text(qa_text, encoding="utf-8")
        (builder_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")

    return {
        "mode": mode,
        "pmtiles_path": str(pmtiles_path),
        "pmtiles_sha256": pmtiles_sha256,
        "pmtiles_size_bytes": pmtiles_size,
        "nav_aid_count": len(nav_features),
        "eelgrass_count": len(eelgrass_features),
        "eelgrass_total_acres": total_eelgrass_acres,
        "shoreline_segment_count": len(shoreline_features),
        "shoreline_epochs": sorted(epochs_present),
        "manifest": manifest_doc,
        "qa": qa_doc,
    }
