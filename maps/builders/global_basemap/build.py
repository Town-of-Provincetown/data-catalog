"""Reproducible Natural Earth v5.1.2 low-zoom (z0-z5) global vector basemap builder (#193).

Imports cleanly using pure Python 3.12 stdlib + ``maps.server.pmtiles``. Spatial
compilation libraries (``shapely``, ``mapbox_vector_tile``, ``pmtiles``) are lazy-imported
only when executing a live build.
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from maps.builders.global_basemap._tiles import (
    DEFAULT_BUFFER_PIXELS,
    DEFAULT_MVT_EXTENT,
    EARTH_HALF_CIRCUMFERENCE,
    encode_mvt_tile,
    lonlat_to_zxy,
    measure_range_pan_telemetry,
    project_geojson_geometry_3857,
    read_pmtiles_tile,
    sha256_file,
    tile_bounds_3857,
    verify_pmtiles,
    write_pmtiles_v3_file,
)
from maps.server.pmtiles import zxy_to_tileid

BUILDER_DIR = Path(__file__).resolve().parent
SOURCES_PATH = BUILDER_DIR / "sources.json"
MANIFEST_PATH = BUILDER_DIR / "manifest.json"
TELEMETRY_PATH = BUILDER_DIR / "telemetry.json"

ASSET_ID = "basemap.global"
DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_FILENAME = "global-basemap.pmtiles"
DEFAULT_PUBLIC_BASE_URL = "https://maps-delivery-production.up.railway.app"
GLOBAL_BOUNDS: tuple[float, float, float, float] = (-180.0, -85.0511, 180.0, 85.0511)
GLOBAL_CENTER: tuple[float, float, int] = (-45.0, 42.0, 3)
GLOBAL_MINZOOM = 0
GLOBAL_MAXZOOM = 5
REQUIRED_LAYERS: tuple[str, ...] = ("land", "ocean", "boundaries", "places")

NORTH_ATLANTIC_PAN_VIEWPOINTS: tuple[tuple[str, float, float, int], ...] = (
    ("North Atlantic overview", -40.0, 42.0, 2),
    ("North Atlantic mid-basin", -40.0, 42.0, 3),
    ("Grand Banks approach", -55.0, 43.0, 4),
    ("Scotian Shelf seam", -65.0, 42.0, 4),
    ("Gulf of Maine", -68.0, 42.5, 5),
    ("Provincetown approach", -70.184311611, 42.050976855, 5),
)

_VECTOR_LAYER_SCHEMA: list[dict[str, Any]] = [
    {
        "id": "land",
        "description": "Natural Earth 1:50m global land polygons (Public Domain)",
        "minzoom": GLOBAL_MINZOOM,
        "maxzoom": GLOBAL_MAXZOOM,
        "fields": {
            "kind": "String",
            "featurecla": "String",
            "scalerank": "Number",
        },
    },
    {
        "id": "ocean",
        "description": "Natural Earth 1:50m ocean and lakes polygons plus 1:10m marine label points",
        "minzoom": GLOBAL_MINZOOM,
        "maxzoom": GLOBAL_MAXZOOM,
        "fields": {
            "kind": "String",
            "name": "String",
            "featurecla": "String",
            "scalerank": "Number",
        },
    },
    {
        "id": "boundaries",
        "description": "Natural Earth 1:50m international and state/province boundary lines",
        "minzoom": GLOBAL_MINZOOM,
        "maxzoom": GLOBAL_MAXZOOM,
        "fields": {
            "kind": "String",
            "scalerank": "Number",
        },
    },
    {
        "id": "places",
        "description": "Natural Earth 1:50m country labels and populated place points",
        "minzoom": GLOBAL_MINZOOM,
        "maxzoom": GLOBAL_MAXZOOM,
        "fields": {
            "kind": "String",
            "name": "String",
            "iso_a3": "String",
            "adm0name": "String",
            "adm1name": "String",
            "scalerank": "Number",
            "pop_max": "Number",
        },
    },
]


def load_sources(sources_path: Path | str = SOURCES_PATH) -> dict[str, Any]:
    """Load the pinned Natural Earth source configuration JSON."""
    return json.loads(Path(sources_path).read_text(encoding="utf-8"))


def _clean_scalar(value: Any) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    return None


def _clean_props(raw: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        cleaned = _clean_scalar(v)
        if cleaned is not None:
            out[str(k)] = cleaned
    return out


def _prop_num(props: Mapping[str, Any], *keys: str, default: float = 0.0) -> float:
    for key in keys:
        val = props.get(key)
        if val is not None:
            try:
                num = float(val)
                if math.isfinite(num):
                    return num
            except (TypeError, ValueError):
                continue
    return default


def _prop_str(props: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _download_with_retry(url: str, dest: Path, *, timeout: float = 60.0, retries: int = 3) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "provincetown-data-catalog-basemap-builder/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status} downloading {url}")
                with tmp.open("wb") as out_fh:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_fh.write(chunk)
            tmp.replace(dest)
            return
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            last_err = exc
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            if attempt < retries:
                time.sleep(min(2.0 * attempt, 5.0))
    raise RuntimeError(f"Failed to download {url} after {retries} attempts: {last_err}")


def fetch_natural_earth_sources(
    cache_dir: Path | str,
    *,
    sources_path: Path | str = SOURCES_PATH,
    verify_pins: bool = True,
) -> tuple[dict[str, Path], list[dict[str, Any]]]:
    """Download (or reuse cached) pinned Natural Earth v5.1.2 GeoJSON sources."""
    cfg = load_sources(sources_path)
    cache_root = Path(cache_dir)
    cache_root.mkdir(parents=True, exist_ok=True)

    paths: dict[str, Path] = {}
    records: list[dict[str, Any]] = []
    for entry in cfg["sources"]:
        name = str(entry["name"])
        filename = str(entry["filename"])
        url = str(entry["url"])
        pinned_sha = str(entry.get("sha256") or "").strip().lower()
        dest = cache_root / filename

        if not dest.is_file():
            _download_with_retry(url, dest)
        actual_sha = sha256_file(dest)
        if verify_pins and pinned_sha and actual_sha != pinned_sha:
            # Re-fetch once in case of stale/corrupt local cache before failing closed.
            _download_with_retry(url, dest)
            actual_sha = sha256_file(dest)
            if actual_sha != pinned_sha:
                raise ValueError(
                    f"Natural Earth source {name} SHA-256 mismatch: "
                    f"expected {pinned_sha}, got {actual_sha}"
                )

        doc = json.loads(dest.read_text(encoding="utf-8"))
        feat_count = len(doc.get("features") or [])
        paths[name] = dest
        rec = dict(entry)
        rec["sha256"] = actual_sha
        rec["size_bytes"] = dest.stat().st_size
        rec["feature_count"] = feat_count
        records.append(rec)

    return paths, records


def _iter_parts(geom: Any) -> list[Any]:
    """Decompose multi-part polygons/lines into individual simple parts for tight STRtree bounds."""
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type in ("MultiPolygon", "MultiLineString", "GeometryCollection"):
        parts: list[Any] = []
        for sub in geom.geoms:
            parts.extend(_iter_parts(sub))
        return parts
    return [geom]


def _load_projected_features(
    source_paths: Mapping[str, Path],
) -> dict[str, list[tuple[Any, dict[str, Any], int, int]]]:
    """Load and project Natural Earth GeoJSONs into EPSG:3857 ``(geom, props, min_z, max_z)`` lists."""
    from shapely import prepare

    by_layer: dict[str, list[tuple[Any, dict[str, Any], int, int]]] = {
        layer: [] for layer in REQUIRED_LAYERS
    }

    def _read_fc(name: str) -> list[dict[str, Any]]:
        doc = json.loads(source_paths[name].read_text(encoding="utf-8"))
        return list(doc.get("features") or [])

    # 1. Land polygons (z0-5)
    for feat in _read_fc("ne_50m_land"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=0.0)
        min_z = 0 if scalerank <= 2 else (2 if scalerank <= 4 else 3)
        props = _clean_props(
            {
                "kind": "land",
                "featurecla": _prop_str(p, "featurecla", "FEATURECLA") or "Land",
                "scalerank": int(round(scalerank)),
            }
        )
        proj = project_geojson_geometry_3857(raw_geom)
        for part in _iter_parts(proj):
            if part.geom_type == "Polygon" and not part.is_empty:
                prepare(part)
                by_layer["land"].append((part, props, min_z, GLOBAL_MAXZOOM))

    # 2. Ocean polygons (z0-5) — prepared for instant contains() fast path on open-ocean tiles!
    for feat in _read_fc("ne_50m_ocean"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        props = _clean_props(
            {
                "kind": "ocean",
                "featurecla": _prop_str(p, "featurecla", "FEATURECLA") or "Ocean",
                "scalerank": int(round(_prop_num(p, "scalerank", "SCALERANK", default=0.0))),
            }
        )
        proj = project_geojson_geometry_3857(raw_geom)
        for part in _iter_parts(proj):
            if part.geom_type == "Polygon" and not part.is_empty:
                prepare(part)
                by_layer["ocean"].append((part, props, 0, GLOBAL_MAXZOOM))

    # 3. Major lakes (z1-5) inside ocean/water layer
    for feat in _read_fc("ne_50m_lakes"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=5.0)
        min_z = 1 if scalerank <= 2 else (3 if scalerank <= 4 else 4)
        props = _clean_props(
            {
                "kind": "lake",
                "name": _prop_str(p, "name", "NAME"),
                "featurecla": _prop_str(p, "featurecla", "FEATURECLA") or "Lake",
                "scalerank": int(round(scalerank)),
            }
        )
        proj = project_geojson_geometry_3857(raw_geom)
        for part in _iter_parts(proj):
            if part.geom_type == "Polygon" and not part.is_empty:
                prepare(part)
                by_layer["ocean"].append((part, props, min_z, GLOBAL_MAXZOOM))

    # 4. Marine water labels (representative interior points from ne_10m_geography_marine_polys)
    for feat in _read_fc("ne_10m_geography_marine_polys"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        name = _prop_str(p, "name", "NAME", "name_en", "NAME_EN")
        if not name:
            continue
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=4.0)
        min_z = 1 if scalerank <= 2 else (3 if scalerank <= 4 else 4)
        proj = project_geojson_geometry_3857(raw_geom)
        if proj.is_empty:
            continue
        label_pt = proj.representative_point()
        props = _clean_props(
            {
                "kind": "marine_label",
                "name": name,
                "featurecla": _prop_str(p, "featurecla", "FEATURECLA") or "ocean",
                "scalerank": int(round(scalerank)),
            }
        )
        by_layer["ocean"].append((label_pt, props, min_z, GLOBAL_MAXZOOM))

    # 5. International boundaries (z0-5)
    for feat in _read_fc("ne_50m_admin_0_boundary_lines_land"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=0.0)
        props = _clean_props({"kind": "country", "scalerank": int(round(scalerank))})
        proj = project_geojson_geometry_3857(raw_geom)
        for part in _iter_parts(proj):
            if part.geom_type == "LineString" and not part.is_empty:
                by_layer["boundaries"].append((part, props, 0, GLOBAL_MAXZOOM))

    # 6. State / province boundaries (z3-5)
    for feat in _read_fc("ne_50m_admin_1_states_provinces_lines"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=3.0)
        props = _clean_props({"kind": "region", "scalerank": int(round(scalerank))})
        proj = project_geojson_geometry_3857(raw_geom)
        for part in _iter_parts(proj):
            if part.geom_type == "LineString" and not part.is_empty:
                by_layer["boundaries"].append((part, props, 3, GLOBAL_MAXZOOM))

    # 7. Country labels (representative points from ne_50m_admin_0_countries)
    for feat in _read_fc("ne_50m_admin_0_countries"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        name = _prop_str(p, "NAME", "name", "ADMIN", "admin")
        if not name:
            continue
        labelrank = _prop_num(p, "LABELRANK", "labelrank", default=4.0)
        min_z = 0 if labelrank <= 2 else (1 if labelrank <= 4 else 2)
        proj = project_geojson_geometry_3857(raw_geom)
        if proj.is_empty:
            continue
        # For multipolygons (e.g., US / Canada), place country label on largest landmass.
        poly_parts = [g for g in _iter_parts(proj) if g.geom_type == "Polygon" and not g.is_empty]
        target_geom = max(poly_parts, key=lambda g: g.area) if poly_parts else proj
        label_pt = target_geom.representative_point()
        props = _clean_props(
            {
                "kind": "country",
                "name": name,
                "iso_a3": _prop_str(p, "ADM0_A3", "ISO_A3", "iso_a3"),
                "scalerank": int(round(labelrank)),
            }
        )
        by_layer["places"].append((label_pt, props, min_z, GLOBAL_MAXZOOM))

    # 8. Populated places (z1-5)
    for feat in _read_fc("ne_50m_populated_places_simple"):
        raw_geom = feat.get("geometry")
        if not raw_geom:
            continue
        p = feat.get("properties") or {}
        name = _prop_str(p, "name", "NAME", "nameascii")
        if not name:
            continue
        scalerank = _prop_num(p, "scalerank", "SCALERANK", default=5.0)
        pop_max = _prop_num(p, "pop_max", "POP_MAX", default=0.0)
        min_z = 1 if scalerank <= 2 else (2 if scalerank <= 4 else (3 if scalerank <= 6 else 4))
        proj = project_geojson_geometry_3857(raw_geom)
        if proj.is_empty:
            continue
        props = _clean_props(
            {
                "kind": "populated_place",
                "name": name,
                "adm0name": _prop_str(p, "adm0name", "ADM0NAME"),
                "adm1name": _prop_str(p, "adm1name", "ADM1NAME"),
                "scalerank": int(round(scalerank)),
                "pop_max": int(round(pop_max)),
            }
        )
        by_layer["places"].append((proj, props, min_z, GLOBAL_MAXZOOM))

    return by_layer


def build_global_manifest(
    *,
    sha256: str,
    size_bytes: int,
    edition: str = DEFAULT_EDITION,
    published_at: str = "2026-12-16T10:45:00Z",
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
    filename: str = DEFAULT_FILENAME,
    sources_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a #191-validated global basemap manifest dictionary (zero external-tool strings)."""
    cfg = sources_cfg if sources_cfg is not None else load_sources()
    base = public_base_url.rstrip("/")
    asset_url = f"{base}/v1/maps/editions/{ASSET_ID}/{edition}/{filename}"
    return {
        "schema_version": 1,
        "manifest_id": "basemap-global-v5-1",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": "v1.0.0",
        "title": "Lightweight Global Vector Basemap (V5.1)",
        "description": (
            "Low-zoom (z0-z5) global vector basemap compiled from pinned Natural Earth "
            "v5.1.2 (Public Domain) covering land, ocean, boundaries, and places for "
            "North Atlantic approach and global fallback outside New England."
        ),
        "assets": [
            {
                "id": ASSET_ID,
                "edition": edition,
                "title": "Global Vector Basemap (z0-z5)",
                "description": (
                    "Deterministic PMTiles v3 MVT archive compiled from Natural Earth v5.1.2 "
                    "1:50m land, ocean, lakes, boundaries, countries, populated places, and "
                    "1:10m marine labels with 64-pixel buffered Web Mercator tile seams."
                ),
                "kind": "vector",
                "format": "pmtiles",
                "encoding": "mvt",
                "quantity": "basemap",
                "delivery_mode": "hosted",
                "url": asset_url,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "bounds": list(GLOBAL_BOUNDS),
                "minzoom": GLOBAL_MINZOOM,
                "maxzoom": GLOBAL_MAXZOOM,
                "resolution": {
                    "description": "z0-z5 Natural Earth 1:50m physical/cultural vectors and 1:10m marine labels"
                },
                "crs": "EPSG:3857",
                "units": "unitless",
                "nodata": None,
                "data_kind": "static",
                "synthetic": False,
                "source_layers": list(REQUIRED_LAYERS),
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": str(cfg.get("license", "Public Domain (Natural Earth v5.1.2)")),
                    "attribution": str(cfg.get("attribution", "Made with Natural Earth (Public Domain)")),
                    "display_warning": "Not for navigation. Low-zoom reference basemap only.",
                    "cache": "PMTiles v3 archive served with Accept-Ranges: bytes and immutable edition URLs.",
                },
                "parents": [
                    {
                        "id": "boundaries.reference",
                        "edition": "2026-12-14.1",
                    }
                ],
                "source_editions": [
                    {
                        "id": "natural-earth-v5.1.2",
                        "provider": "Natural Earth",
                        "edition": str(cfg.get("edition", "v5.1.2")),
                        "updated_at": str(cfg.get("updated_at", "2022-05-13")),
                        "url": str(
                            cfg.get(
                                "repository_url",
                                "https://github.com/nvkelso/natural-earth-vector/tree/f1890d9f152c896d250a77557a5751a93d494776",
                            )
                        ),
                    }
                ],
                "limitations": [
                    "Generalized 1:50m coastlines and boundaries intended for global and North Atlantic overview (z0-z5) only; superseded by regional New England vector tiles at closer zooms.",
                    "Web Mercator latitudes are clamped to [-85.0511, 85.0511] degrees.",
                ],
            }
        ],
    }


def build_global_basemap(
    output_path: Path | str,
    *,
    cache_dir: Path | str,
    edition: str = DEFAULT_EDITION,
    min_zoom: int = GLOBAL_MINZOOM,
    max_zoom: int = GLOBAL_MAXZOOM,
    sources_path: Path | str = SOURCES_PATH,
    update_sources_pins: bool = False,
    manifest_out: Path | str | None = None,
    telemetry_out: Path | str | None = None,
    published_root: Path | None = None,
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
) -> dict[str, Any]:
    """Compile genuine Natural Earth v5.1.2 GeoJSONs into a deterministic z0-z5 PMTiles v3 archive."""
    from shapely.geometry import box
    from shapely.strtree import STRtree

    if min_zoom < 0 or max_zoom < min_zoom or max_zoom > 8:
        raise ValueError(f"Unsupported global basemap zoom range: {min_zoom}..{max_zoom}")

    started = time.monotonic()
    cfg = load_sources(sources_path)
    source_paths, updated_records = fetch_natural_earth_sources(
        cache_dir,
        sources_path=sources_path,
        verify_pins=not update_sources_pins,
    )

    if update_sources_pins:
        new_cfg = dict(cfg)
        new_cfg["sources"] = updated_records
        Path(sources_path).write_text(
            json.dumps(new_cfg, indent=2) + "\n",
            encoding="utf-8",
        )
        cfg = new_cfg

    by_layer = _load_projected_features(source_paths)

    # Build per-layer STRtree spatial indices.
    trees: dict[str, tuple[STRtree, list[tuple[Any, dict[str, Any], int, int]]]] = {}
    for layer_name in REQUIRED_LAYERS:
        items = by_layer[layer_name]
        geoms = [item[0] for item in items]
        trees[layer_name] = (STRtree(geoms), items)

    # Enumerate all (z, x, y) tiles sorted in strictly ascending Hilbert tile_id order.
    coords: list[tuple[int, int, int, int]] = []
    for z in range(min_zoom, max_zoom + 1):
        n = 1 << z
        for x in range(n):
            for y in range(n):
                coords.append((zxy_to_tileid(z, x, y), z, x, y))
    coords.sort(key=lambda item: item[0])

    # Pre-encoded open-ocean fast-path cache: pure open-ocean tiles share identical geometry.
    ocean_only_cache: dict[int, bytes] = {}

    def _tile_generator():
        for _tid, z, x, y in coords:
            left, bottom, right, top = tile_bounds_3857(z, x, y)
            tile_span = right - left
            buf_m = tile_span * (float(DEFAULT_BUFFER_PIXELS) / float(DEFAULT_MVT_EXTENT))
            clip_box = box(
                left - buf_m,
                max(-EARTH_HALF_CIRCUMFERENCE, bottom - buf_m),
                right + buf_m,
                min(EARTH_HALF_CIRCUMFERENCE, top + buf_m),
            )

            layer_features: dict[str, list[tuple[Any, dict[str, Any]]]] = {}
            pure_ocean_possible = True

            for layer_name in REQUIRED_LAYERS:
                tree, items = trees[layer_name]
                hit_indices = tree.query(clip_box)
                selected: list[tuple[Any, dict[str, Any]]] = []
                for idx in hit_indices:
                    geom, props, f_min_z, f_max_z = items[int(idx)]
                    if z < f_min_z or z > f_max_z:
                        continue
                    if layer_name == "ocean" and props.get("kind") == "ocean":
                        if geom.contains(clip_box):
                            selected.append((clip_box, props))
                        elif geom.intersects(clip_box):
                            selected.append((geom, props))
                            pure_ocean_possible = False
                    else:
                        if geom.intersects(clip_box):
                            selected.append((geom, props))
                            pure_ocean_possible = False
                if selected:
                    layer_features[layer_name] = selected

            if not layer_features:
                continue

            # Fast path for pure open-ocean interior tiles (identical quantized buffered rectangle).
            is_interior_tile = 0 < y < ((1 << z) - 1)
            if (
                pure_ocean_possible
                and is_interior_tile
                and list(layer_features.keys()) == ["ocean"]
                and len(layer_features["ocean"]) == 1
            ):
                cached = ocean_only_cache.get(z)
                if cached is None:
                    cached = encode_mvt_tile(
                        z,
                        x,
                        y,
                        layer_features,
                        extent=DEFAULT_MVT_EXTENT,
                        buffer_pixels=DEFAULT_BUFFER_PIXELS,
                        simplify_tolerance_px=0.0,
                    )
                    ocean_only_cache[z] = cached
                mvt_bytes = cached
            else:
                # Mild zoom-adaptive simplification (0.4 px) for compact low-zoom tiles.
                mvt_bytes = encode_mvt_tile(
                    z,
                    x,
                    y,
                    layer_features,
                    extent=DEFAULT_MVT_EXTENT,
                    buffer_pixels=DEFAULT_BUFFER_PIXELS,
                    simplify_tolerance_px=0.4,
                )

            if mvt_bytes:
                yield (z, x, y, mvt_bytes)

    metadata: dict[str, Any] = {
        "name": "Provincetown Data Catalog Global Vector Basemap",
        "description": (
            "Lightweight global low-zoom (z0-z5) vector basemap compiled from "
            "Natural Earth v5.1.2 (Public Domain)."
        ),
        "attribution": str(cfg.get("attribution", "Made with Natural Earth (Public Domain)")),
        "type": "baselayer",
        "format": "pbf",
        "version": edition,
        "bounds": ",".join(str(v) for v in GLOBAL_BOUNDS),
        "center": f"{GLOBAL_CENTER[0]},{GLOBAL_CENTER[1]},{GLOBAL_CENTER[2]}",
        "minzoom": str(min_zoom),
        "maxzoom": str(max_zoom),
        "vector_layers": _VECTOR_LAYER_SCHEMA,
    }

    out_file = Path(output_path)
    write_info = write_pmtiles_v3_file(
        out_file,
        _tile_generator(),
        metadata=metadata,
        bounds=GLOBAL_BOUNDS,
        center=GLOBAL_CENTER,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        precompressed_gzip=False,
    )

    # Verify North Atlantic mid-basin & 2x2 seam tiles decode cleanly.
    seam_samples: list[tuple[int, int, int]] = [
        lonlat_to_zxy(-40.0, 42.0, min(max(min_zoom, 3), max_zoom)),
        lonlat_to_zxy(-70.184311611, 42.050976855, min(max(min_zoom, 3), max_zoom)),
    ]
    seam_z = min(max(min_zoom, 4), max_zoom)
    _, sx, sy = lonlat_to_zxy(-65.0, 42.0, seam_z)
    n_seam = 1 << seam_z
    for dx in (0, 1):
        for dy in (0, 1):
            seam_samples.append((seam_z, min(sx + dx, n_seam - 1), min(sy + dy, n_seam - 1)))

    verify_res = verify_pmtiles(
        out_file,
        expected_sha256=write_info["sha256"],
        expected_minzoom=min_zoom,
        expected_maxzoom=max_zoom,
        required_layers=REQUIRED_LAYERS,
        expected_bounds=GLOBAL_BOUNDS,
        sample_tiles=seam_samples,
        strict=True,
    )

    manifest_doc = build_global_manifest(
        sha256=write_info["sha256"],
        size_bytes=write_info["size_bytes"],
        edition=edition,
        public_base_url=public_base_url,
        filename=out_file.name,
        sources_cfg=cfg,
    )
    if manifest_out is not None:
        m_path = Path(manifest_out)
        m_path.parent.mkdir(parents=True, exist_ok=True)
        m_path.write_text(json.dumps(manifest_doc, indent=2) + "\n", encoding="utf-8")

    telemetry = measure_range_pan_telemetry(
        out_file,
        asset_id=ASSET_ID,
        edition=edition,
        filename=out_file.name,
        viewpoints=NORTH_ATLANTIC_PAN_VIEWPOINTS,
        published_root=published_root,
    )
    telemetry["build_duration_seconds"] = round(time.monotonic() - started, 2)
    telemetry["addressed_tiles_count"] = verify_res["addressed_tiles_count"]
    telemetry["tile_entries_count"] = verify_res["tile_entries_count"]
    telemetry["tile_contents_count"] = verify_res["tile_contents_count"]
    telemetry["sha256"] = write_info["sha256"]

    if telemetry_out is not None:
        t_path = Path(telemetry_out)
        t_path.parent.mkdir(parents=True, exist_ok=True)
        t_path.write_text(json.dumps(telemetry, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "archive": str(out_file),
        "size_bytes": write_info["size_bytes"],
        "sha256": write_info["sha256"],
        "tiles_written": write_info["tiles_written"],
        "verification": verify_res,
        "telemetry": telemetry,
        "manifest": manifest_doc,
    }


def check_north_atlantic_seam(path: Path | str) -> dict[str, Any]:
    """Decode mid-Atlantic z3 tile and 2x2 z4 seam tiles and return byte-size diagnostics."""
    results: dict[str, int] = {}
    for label, lon, lat, z in (
        ("mid_atlantic_z3", -40.0, 42.0, 3),
        ("provincetown_z3", -70.184311611, 42.050976855, 3),
    ):
        tz, tx, ty = lonlat_to_zxy(lon, lat, z)
        raw = read_pmtiles_tile(path, tz, tx, ty, decompress=True)
        results[label] = len(raw) if raw else 0

    _, cx, cy = lonlat_to_zxy(-65.0, 42.0, 4)
    for dx in (0, 1):
        for dy in (0, 1):
            raw = read_pmtiles_tile(path, 4, cx + dx, cy + dy, decompress=True)
            results[f"seam_z4_{cx + dx}_{cy + dy}"] = len(raw) if raw else 0
    return results
