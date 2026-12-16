"""Reproducible NOAA S-57 ENC shoals (z0-9) and detailed nautical (z10-14) builder (#195).

Imports cleanly using pure Python 3.12 stdlib + ``maps.builders.global_basemap._tiles``
+ ``maps.server.pmtiles``. Spatial and vector-tile build libraries (``pyogrio``,
``shapely``, ``mercantile``, ``mapbox_vector_tile``, ``pmtiles``, ``numpy``) are
lazy-imported only inside live build and geometry helper functions.
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import gzip
import json
import math
import multiprocessing
import os
import re
import struct
import time
import urllib.error
import urllib.request
import warnings
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from maps.builders.global_basemap._tiles import (
    DEFAULT_BUFFER_PIXELS,
    DEFAULT_MVT_EXTENT,
    EARTH_HALF_CIRCUMFERENCE,
    EARTH_RADIUS_M,
    WEB_MERCATOR_MAX_LAT,
    bbox_to_tile_ranges,
    lonlat_to_3857,
    lonlat_to_zxy,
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
QA_REPORT_PATH = BUILDER_DIR / "qa_report.json"

DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_PUBLIC_BASE_URL = "https://maps-delivery-production.up.railway.app"

SHOALS_ASSET_ID = "basemap.nautical-shoals"
SHOALS_FILENAME = "shoals-new-england.pmtiles"
SHOALS_MINZOOM = 0
SHOALS_MAXZOOM = 9
SHOALS_LAYERS: tuple[str, ...] = ("shoals",)
SHOALS_MAX_DRVAL2_M = 5.5

DETAIL_ASSET_ID = "basemap.nautical-enc-detail"
DETAIL_FILENAME = "noaa-enc-new-england.pmtiles"
DETAIL_MINZOOM = 10
DETAIL_MAXZOOM = 14
DETAIL_LAYERS: tuple[str, ...] = (
    "depare",
    "drgare",
    "depcnt",
    "sndwav",
    "soundg",
    "sbdare",
)

NE_BOUNDS: tuple[float, float, float, float] = (-74.0, 40.5, -66.5, 47.6)
SHOALS_CENTER: tuple[float, float, int] = (-70.1846, 42.0528, 8)
DETAIL_CENTER: tuple[float, float, int] = (-70.1846, 42.0528, 12)

SCALE_PRIORITY: tuple[str, ...] = ("US6", "US5", "US4")
SHOALS_SCALE_PRIORITY: tuple[str, ...] = ("US6", "US5", "US4", "US3", "US2")

REQUIRED_SDAT_MLLW = 12
REQUIRED_DUNI_METERS = 1
OGR_S57_OPTIONS_VALUE = "SPLIT_MULTIPOINT=ON,ADD_SOUNDG_DEPTH=ON,LIST_AS_STRING=ON"

# Exact 4-key MLLW vertical datum contract required by #191 and #195 verification.
VERTICAL_DATUM: dict[str, str] = {
    "datum": "MLLW",
    "epoch": "1983-2001",
    "units": "m",
    "positive": "down",
}

NOAA_LICENSE = "Public Domain (U.S. Government, 17 U.S.C. \u00a7 105)"
NOAA_ATTRIBUTION = "NOAA Office of Coast Survey ENC (not for navigation)"
NOAA_DISPLAY_WARNING = (
    "Not for navigation. Display-only bathymetry and nautical chart layers "
    "derived from NOAA S-57 ENC cells (raw meters below MLLW)."
)
NOAA_CACHE_POLICY = (
    "PMTiles v3 archive served with Accept-Ranges: bytes and immutable edition URLs."
)

STATE_ENC_URLS: tuple[tuple[str, str, str], ...] = (
    ("ME", "ME_ENCs.zip", "https://charts.noaa.gov/ENCs/ME_ENCs.zip"),
    ("NH", "NH_ENCs.zip", "https://charts.noaa.gov/ENCs/NH_ENCs.zip"),
    ("MA", "MA_ENCs.zip", "https://charts.noaa.gov/ENCs/MA_ENCs.zip"),
    ("RI", "RI_ENCs.zip", "https://charts.noaa.gov/ENCs/RI_ENCs.zip"),
    ("CT", "CT_ENCs.zip", "https://charts.noaa.gov/ENCs/CT_ENCs.zip"),
)
ENC_PROD_CAT_URL = "https://charts.noaa.gov/ENCs/ENCProdCat.xml"

PROVINCETOWN_LON = -70.184311611
PROVINCETOWN_LAT = 42.050976855

_CELL_ID_RE = re.compile(r"^US([1-6])[A-Z0-9]{4,}$")
_S57_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")

# Per-layer zoom bounds for detailed ENC archive (z10-z14).
DETAIL_LAYER_ZOOMS: dict[str, tuple[int, int]] = {
    "depare": (10, 14),
    "drgare": (10, 14),
    "depcnt": (12, 14),
    "sndwav": (12, 14),
    "soundg": (12, 14),
    "sbdare": (14, 14),
}

# Sounding thinning grid sizes (NxN cells per tile; None = full unthinned soundings).
SOUNDG_THIN_GRID: dict[int, int | None] = {
    12: 16,
    13: 32,
    14: None,
}

# Zoom-dependent simplification tolerance in MVT pixels (extent=4096).
SHOALS_SIMPLIFY_PX: dict[int, float] = {
    0: 2.0,
    1: 2.0,
    2: 1.5,
    3: 1.5,
    4: 1.2,
    5: 1.0,
    6: 0.9,
    7: 0.8,
    8: 0.6,
    9: 0.4,
}
DETAIL_SIMPLIFY_PX: dict[int, float] = {
    10: 1.0,
    11: 0.8,
    12: 0.6,
    13: 0.0,
    14: 0.0,
}

_SHOALS_VECTOR_LAYERS: list[dict[str, Any]] = [
    {
        "id": "shoals",
        "description": "Dissolved NOAA ENC shallow depth areas (DEPARE where DRVAL2 <= 5.5 m MLLW)",
        "minzoom": SHOALS_MINZOOM,
        "maxzoom": SHOALS_MAXZOOM,
        "fields": {},
    }
]

_DETAIL_VECTOR_LAYERS: list[dict[str, Any]] = [
    {
        "id": "depare",
        "description": "NOAA ENC depth areas (DEPARE) in raw meters MLLW",
        "minzoom": 10,
        "maxzoom": 14,
        "fields": {"DRVAL1": "Number", "DRVAL2": "Number"},
    },
    {
        "id": "drgare",
        "description": "NOAA ENC dredged channels and basins (DRGARE) in raw meters MLLW",
        "minzoom": 10,
        "maxzoom": 14,
        "fields": {"DRVAL1": "Number", "DRVAL2": "Number", "OBJNAM": "String"},
    },
    {
        "id": "depcnt",
        "description": "NOAA ENC depth contour lines (DEPCNT) in raw meters MLLW",
        "minzoom": 12,
        "maxzoom": 14,
        "fields": {"VALDCO": "Number"},
    },
    {
        "id": "sndwav",
        "description": "NOAA ENC sand waves (SNDWAV; mixed Point, LineString, and Polygon features)",
        "minzoom": 12,
        "maxzoom": 14,
        "fields": {"OBJNAM": "String"},
    },
    {
        "id": "soundg",
        "description": "NOAA ENC soundings (SOUNDG) with raw meter VALSOU depth below MLLW",
        "minzoom": 12,
        "maxzoom": 14,
        "fields": {"VALSOU": "Number"},
    },
    {
        "id": "sbdare",
        "description": "NOAA ENC seabed nature features (SBDARE) preserving raw S-57 NATSUR codes",
        "minzoom": 14,
        "maxzoom": 14,
        "fields": {"NATSUR": "String"},
    },
]

# Copy-on-write fork globals populated strictly before ProcessPoolExecutor dispatch.
_FORK_TILE_CONTEXT: dict[str, Any] = {}


@dataclass(frozen=True)
class EncCellRecord:
    """Normalized DSID / DSPM metadata for a single NOAA S-57 ENC cell."""

    cell_id: str
    dsnm: str
    scale_band: str
    source_zip: str
    edition: str
    update: str
    uadt: str | None
    isdt: str | None
    updated_at: str
    cscl: int | None
    sdat: int | None
    duni: int | None
    title: str | None = None
    path: str | None = None

    def to_source_edition(self) -> dict[str, Any]:
        """Serialize into a #191 schema-compliant ``source_editions`` entry."""
        entry: dict[str, Any] = {
            "id": self.cell_id,
            "provider": "NOAA Office of Coast Survey",
            "source": self.source_zip,
            "edition": self.edition,
            "updated_at": self.updated_at,
            "scale_band": self.scale_band,
        }
        return entry

    def to_qa_dict(self) -> dict[str, Any]:
        """Serialize full privacy-safe cell audit record (no local filesystem paths)."""
        out: dict[str, Any] = {
            "cell_id": self.cell_id,
            "dsnm": self.dsnm,
            "scale_band": self.scale_band,
            "source_zip": self.source_zip,
            "edition": self.edition,
            "update": self.update,
            "uadt": self.uadt,
            "isdt": self.isdt,
            "updated_at": self.updated_at,
            "cscl": self.cscl,
            "sdat": self.sdat,
            "duni": self.duni,
        }
        if self.title:
            out["title"] = self.title
        return out


# --- Pure-Stdlib Normalization, Filtering & Metadata Helpers ---


def load_sources(sources_path: Path | str = SOURCES_PATH) -> dict[str, Any]:
    """Load the pinned NOAA ENC source configuration JSON."""
    return json.loads(Path(sources_path).read_text(encoding="utf-8"))


def normalize_s57_date(raw: Any) -> str | None:
    """Normalize an S-57 ``YYYYMMDD`` (or ISO ``YYYY-MM-DD``) date string to ``YYYY-MM-DD``."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    match = _S57_DATE_RE.match(text)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return text
    return None


def _coerce_python_value(value: Any) -> Any:
    """Convert NumPy scalars/arrays and lists into pure Python primitives without importing numpy."""
    if value is None:
        return None
    # Handle numpy.ndarray or list/tuple sequences cleanly without importing numpy at top level.
    if hasattr(value, "tolist") and not isinstance(value, (bytes, bytearray, str)):
        value = value.tolist()
    if hasattr(value, "item") and callable(value.item) and not isinstance(value, (bytes, bytearray, str, dict)):
        try:
            value = value.item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _clean_finite_float(value: Any) -> float | None:
    val = _coerce_python_value(value)
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (list, tuple)):
        if not val:
            return None
        val = val[0]
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return round(num, 4)


def _clean_text_attr(value: Any) -> str | None:
    val = _coerce_python_value(value)
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (list, tuple)):
        parts: list[str] = []
        for item in val:
            item_val = _coerce_python_value(item)
            if item_val is None:
                continue
            if isinstance(item_val, float) and not math.isfinite(item_val):
                continue
            text = str(item_val).strip()
            if text:
                parts.append(text)
        joined = ",".join(parts)
        return joined if joined else None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    text = str(val).strip()
    return text if text else None


def clean_s57_properties(layer_name: str, raw_props: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize raw S-57 attributes into clean raw-meter MVT properties.

    - Maps ``SOUNDG`` depth via ``VALSOU = coalesce(VALSOU, DEPTH)`` (raw meters MLLW).
    - Strips non-finite (``NaN`` / ``Inf``) numeric values via ``math.isfinite``.
    - Normalizes ``np.ndarray`` / list values (e.g. ``NATSUR`` lists -> comma-joined string).
    - Preserves exact S-57 attribute names: ``DRVAL1``, ``DRVAL2``, ``VALDCO``,
      ``VALSOU``, ``NATSUR``, ``OBJNAM``.
    """
    lyr = layer_name.lower()
    out: dict[str, Any] = {}

    if lyr == "shoals":
        return {}

    if lyr == "depare":
        drval1 = _clean_finite_float(raw_props.get("DRVAL1"))
        drval2 = _clean_finite_float(raw_props.get("DRVAL2"))
        if drval1 is not None:
            out["DRVAL1"] = drval1
        if drval2 is not None:
            out["DRVAL2"] = drval2
        return out

    if lyr == "drgare":
        drval1 = _clean_finite_float(raw_props.get("DRVAL1"))
        drval2 = _clean_finite_float(raw_props.get("DRVAL2"))
        objnam = _clean_text_attr(raw_props.get("OBJNAM"))
        if drval1 is not None:
            out["DRVAL1"] = drval1
        if drval2 is not None:
            out["DRVAL2"] = drval2
        if objnam is not None:
            out["OBJNAM"] = objnam
        return out

    if lyr == "depcnt":
        valdco = _clean_finite_float(raw_props.get("VALDCO"))
        if valdco is not None:
            out["VALDCO"] = valdco
        return out

    if lyr == "soundg":
        valsou = _clean_finite_float(raw_props.get("VALSOU"))
        if valsou is None:
            valsou = _clean_finite_float(raw_props.get("DEPTH"))
        if valsou is not None:
            out["VALSOU"] = valsou
        return out

    if lyr == "sbdare":
        natsur = _clean_text_attr(raw_props.get("NATSUR"))
        if natsur is not None:
            out["NATSUR"] = natsur
        return out

    if lyr == "sndwav":
        objnam = _clean_text_attr(raw_props.get("OBJNAM"))
        if objnam is not None:
            out["OBJNAM"] = objnam
        return out

    return out


def filter_mllw_cells(
    records: Sequence[EncCellRecord],
) -> tuple[list[EncCellRecord], list[dict[str, Any]]]:
    """Filter NOAA ENC cell records strictly to MLLW (``DSPM_SDAT == 12``) in meters (``DSPM_DUNI == 1``).

    Returns ``(included_mllw_cells, excluded_audit_records)``.
    """
    included: list[EncCellRecord] = []
    excluded: list[dict[str, Any]] = []
    for rec in records:
        reasons: list[str] = []
        if rec.sdat != REQUIRED_SDAT_MLLW:
            reasons.append(
                f"non-MLLW sounding datum DSPM_SDAT={rec.sdat} (required {REQUIRED_SDAT_MLLW} MLLW)"
            )
        if rec.duni != REQUIRED_DUNI_METERS:
            reasons.append(
                f"non-meter depth units DSPM_DUNI={rec.duni} (required {REQUIRED_DUNI_METERS} meters)"
            )
        if reasons:
            entry = rec.to_qa_dict()
            entry["reason"] = "; ".join(reasons)
            excluded.append(entry)
        else:
            included.append(rec)
    return included, excluded


def _parse_prodcat_titles(xml_path: Path) -> dict[str, str]:
    """Extract cell_id -> official NOAA title (lname) from ``ENCProdCat.xml`` using stdlib XML."""
    titles: dict[str, str] = {}
    if not xml_path.is_file():
        return titles
    for _event, elem in ET.iterparse(str(xml_path), events=("end",)):
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "cell":
            name_el = None
            lname_el = None
            for child in elem:
                ctag = child.tag.rsplit("}", 1)[-1]
                if ctag == "name" and child.text:
                    name_el = child.text.strip()
                elif ctag == "lname" and child.text:
                    lname_el = child.text.strip()
            if name_el and lname_el:
                titles[name_el] = lname_el
            elem.clear()
    return titles


def _download_file(
    url: str,
    dest: Path,
    *,
    timeout: float = 120.0,
    retries: int = 3,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    """Download ``url`` to ``dest`` (or reuse existing file + HEAD metadata)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "provincetown-data-catalog-enc-builder/1.0"}

    if reuse_existing and dest.is_file() and dest.stat().st_size > 0:
        etag: str | None = None
        last_modified: str | None = None
        try:
            req = urllib.request.Request(url, method="HEAD", headers=headers)
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                etag = resp.headers.get("ETag")
                last_modified = resp.headers.get("Last-Modified")
        except (urllib.error.URLError, OSError):
            pass
        return {
            "url": url,
            "filename": dest.name,
            "size_bytes": dest.stat().st_size,
            "sha256": sha256_file(dest),
            "etag": etag,
            "last_modified": last_modified,
        }

    tmp = dest.with_suffix(dest.suffix + ".part")
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status} downloading {url}")
                etag = resp.headers.get("ETag")
                last_modified = resp.headers.get("Last-Modified")
                with tmp.open("wb") as out_fh:
                    while True:
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_fh.write(chunk)
            tmp.replace(dest)
            return {
                "url": url,
                "filename": dest.name,
                "size_bytes": dest.stat().st_size,
                "sha256": sha256_file(dest),
                "etag": etag,
                "last_modified": last_modified,
            }
        except (urllib.error.URLError, OSError, RuntimeError) as exc:
            last_err = exc
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            if attempt < retries:
                time.sleep(min(2.0 * attempt, 5.0))
    raise RuntimeError(f"Failed to download {url} after {retries} attempts: {last_err}")


def fetch_and_extract_noaa_encs(
    cache_dir: Path | str,
    *,
    extract_dir: Path | str | None = None,
    reuse_existing: bool = True,
) -> tuple[dict[str, tuple[Path, str]], Path, dict[str, Any]]:
    """Download 5 state ENC zips + ``ENCProdCat.xml`` and extract deduplicated cell directories.

    Returns ``(cell_map, prodcat_xml_path, download_metadata)`` where ``cell_map`` maps
    ``cell_id -> (path_to_dot_000, source_zip_filename)``.
    """
    cache_root = Path(cache_dir)
    cache_root.mkdir(parents=True, exist_ok=True)
    ext_root = Path(extract_dir) if extract_dir is not None else cache_root / "extracted"
    ext_root.mkdir(parents=True, exist_ok=True)

    state_records: list[dict[str, Any]] = []
    cell_map: dict[str, tuple[Path, str]] = {}

    for state, filename, url in STATE_ENC_URLS:
        zip_path = cache_root / filename
        meta = _download_file(url, zip_path, reuse_existing=reuse_existing)
        cells_in_zip: set[str] = set()
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                parts = Path(info.filename).parts
                if len(parts) < 2:
                    continue
                cell_folder = parts[-2]
                fname = parts[-1]
                if not _CELL_ID_RE.match(cell_folder):
                    continue
                if fname.endswith(".000"):
                    cells_in_zip.add(Path(fname).stem)
                dest_dir = ext_root / cell_folder
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest_file = dest_dir / fname
                if not dest_file.exists():
                    dest_file.write_bytes(zf.read(info))
        for cell_id in sorted(cells_in_zip):
            dot000 = ext_root / cell_id / f"{cell_id}.000"
            if dot000.is_file() and cell_id not in cell_map:
                cell_map[cell_id] = (dot000, filename)
        state_records.append(
            {
                "state": state,
                "filename": filename,
                "url": url,
                "size_bytes": meta["size_bytes"],
                "sha256": meta["sha256"],
                "etag": meta["etag"],
                "last_modified": meta["last_modified"],
                "cell_count": len(cells_in_zip),
            }
        )

    prodcat_path = cache_root / "ENCProdCat.xml"
    prodcat_meta = _download_file(ENC_PROD_CAT_URL, prodcat_path, reuse_existing=reuse_existing)

    download_summary = {
        "state_archives": state_records,
        "catalog_metadata": prodcat_meta,
        "unique_cell_count": len(cell_map),
    }
    return cell_map, prodcat_path, download_summary


# --- Lazy-Imported Spatial Scale-Band Deduplication & S-57 Reading ---


_S57_CONFIGURED = False


def _configure_s57_driver() -> Any:
    """Configure GDAL S-57 options once per process before opening any ``.000`` cell."""
    global _S57_CONFIGURED
    os.environ["OGR_S57_OPTIONS"] = OGR_S57_OPTIONS_VALUE
    import pyogrio

    if not _S57_CONFIGURED:
        pyogrio.set_gdal_config_options({"OGR_S57_OPTIONS": OGR_S57_OPTIONS_VALUE})
        _S57_CONFIGURED = True
    return pyogrio


def _extract_polygonal(geom: Any) -> Any:
    """Extract only polygonal components (Area/MultiPolygon) from a Shapely geometry."""
    from shapely.geometry import GeometryCollection, MultiPolygon, Polygon

    if geom is None or geom.is_empty:
        return GeometryCollection()
    gtype = geom.geom_type
    if gtype == "Polygon":
        return geom
    if gtype == "MultiPolygon":
        return geom
    if gtype == "GeometryCollection":
        polys: list[Any] = []
        for sub in geom.geoms:
            if sub.is_empty:
                continue
            if sub.geom_type == "Polygon":
                polys.append(sub)
            elif sub.geom_type == "MultiPolygon":
                polys.extend(g for g in sub.geoms if not g.is_empty)
        if not polys:
            return GeometryCollection()
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    return GeometryCollection()


def _explode_by_dim(geom: Any, want_dim: int | None = None) -> list[Any]:
    """Explode a 2D geometry (including GeometryCollection) into homogeneous simple/multi parts."""
    if geom is None or geom.is_empty:
        return []
    gtype = geom.geom_type
    if gtype in ("Point", "MultiPoint"):
        if want_dim is not None and want_dim != 0:
            return []
        return [geom] if gtype == "Point" else [g for g in geom.geoms if not g.is_empty]
    if gtype in ("LineString", "MultiLineString"):
        if want_dim is not None and want_dim != 1:
            return []
        return [geom] if gtype == "LineString" else [g for g in geom.geoms if not g.is_empty]
    if gtype in ("Polygon", "MultiPolygon"):
        if want_dim is not None and want_dim != 2:
            return []
        return [geom] if gtype == "Polygon" else [g for g in geom.geoms if not g.is_empty]
    if gtype == "GeometryCollection":
        parts: list[Any] = []
        for sub in geom.geoms:
            parts.extend(_explode_by_dim(sub, want_dim=want_dim))
        return parts
    return []


def _geom_dim(geom: Any) -> int:
    gtype = geom.geom_type
    if gtype in ("Point", "MultiPoint"):
        return 0
    if gtype in ("LineString", "MultiLineString"):
        return 1
    if gtype in ("Polygon", "MultiPolygon"):
        return 2
    return -1


def deduplicate_scale_bands(
    bbox_geom: Any,
    band_footprints: Mapping[str, Sequence[Any]],
    *,
    priority: Sequence[str] = SCALE_PRIORITY,
) -> dict[str, Any]:
    """Compute strict hierarchical overlap clip masks (``US6 > US5 > US4``).

    Implements the exact set-difference precedence rules:
      - ``clip_6 = bbox``
      - ``clip_5 = bbox \\ union(buffer(fp_6, 0))``
      - ``clip_4 = bbox \\ union(buffer(fp_6 ∪ fp_5, 0))``
    (generalized cleanly to any ordered ``priority`` sequence).

    Returns a mapping containing:
      - ``clip_masks``: ``dict[band, Geometry]`` polygonal clip mask for each band
      - ``higher_unions``: ``dict[band, Geometry]`` union of all strictly higher bands
      - ``band_unions``: ``dict[band, Geometry]`` dissolved footprint per band clipped to bbox
      - ``residual_overlaps``: ``dict[band, float]`` empirical area of ``higher_union ∩ clip_mask``
        (guaranteed ``0.0``)
    """
    from shapely import force_2d, make_valid, unary_union
    from shapely.geometry import GeometryCollection

    bbox_clean = _extract_polygonal(make_valid(force_2d(bbox_geom)).buffer(0))
    clip_masks: dict[str, Any] = {}
    higher_unions: dict[str, Any] = {}
    band_unions: dict[str, Any] = {}
    residual_overlaps: dict[str, float] = {}

    accumulated_higher: list[Any] = []

    for band in priority:
        if not accumulated_higher:
            higher_u = GeometryCollection()
            clip_b = bbox_clean
        else:
            higher_u = _extract_polygonal(make_valid(unary_union(accumulated_higher)).buffer(0))
            clip_b = _extract_polygonal(make_valid(bbox_clean.difference(higher_u)).buffer(0))

        higher_unions[band] = higher_u
        clip_masks[band] = clip_b
        residual_overlaps[band] = (
            float(higher_u.intersection(clip_b).area)
            if (not higher_u.is_empty and not clip_b.is_empty)
            else 0.0
        )

        raw_fps = [g for g in band_footprints.get(band, ()) if g is not None and not g.is_empty]
        if raw_fps:
            clipped_fps: list[Any] = []
            for fp in raw_fps:
                g2 = make_valid(force_2d(fp)).buffer(0)
                inter = _extract_polygonal(g2.intersection(bbox_clean))
                if not inter.is_empty:
                    clipped_fps.append(inter)
            band_u = (
                _extract_polygonal(make_valid(unary_union(clipped_fps)).buffer(0))
                if clipped_fps
                else GeometryCollection()
            )
        else:
            band_u = GeometryCollection()

        band_unions[band] = band_u
        if not band_u.is_empty:
            accumulated_higher.append(band_u)

    return {
        "priority": list(priority),
        "clip_masks": clip_masks,
        "higher_unions": higher_unions,
        "band_unions": band_unions,
        "residual_overlaps": residual_overlaps,
    }


def _project_geom_4326_to_3857(geom: Any) -> Any:
    """Project a 2D WGS84 Shapely geometry to EPSG:3857 meters."""
    if geom.is_empty:
        return geom
    gtype = geom.geom_type
    if gtype == "Point":
        from shapely.geometry import Point

        px, py = lonlat_to_3857(geom.x, geom.y)
        return Point(px, py)

    import numpy as np
    from shapely import force_2d, make_valid, transform

    g2 = force_2d(geom) if geom.has_z else geom

    def _fn(coords: Any) -> Any:
        lon = np.clip(coords[:, 0], -180.0, 180.0)
        lat = np.clip(coords[:, 1], -WEB_MERCATOR_MAX_LAT, WEB_MERCATOR_MAX_LAT)
        x = EARTH_RADIUS_M * np.radians(lon)
        y = EARTH_RADIUS_M * np.log(np.tan(np.pi / 4.0 + np.radians(lat) / 2.0))
        return np.column_stack((x, y))

    proj = transform(g2, _fn)
    if gtype in ("Polygon", "MultiPolygon", "GeometryCollection") and not proj.is_valid:
        proj = make_valid(proj)
    return proj


def _read_cell_dsid(
    cell_path: Path,
    source_zip: str,
    title_map: Mapping[str, str],
) -> tuple[EncCellRecord, set[str]]:
    """Read DSID metadata and layer list from a single S-57 ``.000`` cell."""
    pyogrio = _configure_s57_driver()
    cell_id = cell_path.stem
    scale_band = cell_id[:3]
    layers = {str(row[0]) for row in pyogrio.list_layers(cell_path)}

    meta, _fids, _geom_wkb, field_data = pyogrio.raw.read(cell_path, layer="DSID")
    field_names = list(meta["fields"])
    row: dict[str, Any] = {}
    for idx, fname in enumerate(field_names):
        col = field_data[idx]
        row[fname] = _coerce_python_value(col[0]) if len(col) > 0 else None

    dsnm = str(row.get("DSID_DSNM") or f"{cell_id}.000").strip()
    edtn = str(row.get("DSID_EDTN") if row.get("DSID_EDTN") is not None else "1").strip()
    updn = str(row.get("DSID_UPDN") if row.get("DSID_UPDN") is not None else "0").strip()
    uadt = normalize_s57_date(row.get("DSID_UADT"))
    isdt = normalize_s57_date(row.get("DSID_ISDT"))
    valid_dates = [d for d in (isdt, uadt) if d is not None]
    updated_at = max(valid_dates) if valid_dates else "2026-12-16"

    cscl_raw = row.get("DSPM_CSCL")
    sdat_raw = row.get("DSPM_SDAT")
    duni_raw = row.get("DSPM_DUNI")
    cscl = int(cscl_raw) if cscl_raw is not None and math.isfinite(float(cscl_raw)) else None
    sdat = int(sdat_raw) if sdat_raw is not None and math.isfinite(float(sdat_raw)) else None
    duni = int(duni_raw) if duni_raw is not None and math.isfinite(float(duni_raw)) else None

    rec = EncCellRecord(
        cell_id=cell_id,
        dsnm=dsnm,
        scale_band=scale_band,
        source_zip=source_zip,
        edition=edtn,
        update=updn,
        uadt=uadt,
        isdt=isdt,
        updated_at=updated_at,
        cscl=cscl,
        sdat=sdat,
        duni=duni,
        title=title_map.get(cell_id),
        path=str(cell_path),
    )
    return rec, layers


def _read_cell_footprint(cell_path: Path, available_layers: set[str], bbox_wgs84: Any) -> Any:
    """Extract cell coverage polygon from ``M_COVR`` (``CATCOV == 1``), falling back to ``DEPARE``."""
    pyogrio = _configure_s57_driver()
    from shapely import force_2d, from_wkb, make_valid, unary_union
    from shapely.geometry import GeometryCollection

    def _collect_from(layer_name: str, require_catcov_1: bool) -> list[Any]:
        if layer_name not in available_layers:
            return []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            meta, _fids, geom_wkb, field_data = pyogrio.raw.read(cell_path, layer=layer_name)
        if geom_wkb is None or len(geom_wkb) == 0:
            return []
        fnames = list(meta["fields"])
        catcov_col = (
            field_data[fnames.index("CATCOV")].tolist()
            if (require_catcov_1 and "CATCOV" in fnames)
            else None
        )
        geoms = force_2d(from_wkb(geom_wkb, on_invalid="fix"))
        out: list[Any] = []
        for i, g in enumerate(geoms):
            if g is None or g.is_empty:
                continue
            if catcov_col is not None and catcov_col[i] != 1:
                continue
            if not g.is_valid:
                g = make_valid(g)
            inter = _extract_polygonal(g.intersection(bbox_wgs84))
            if not inter.is_empty:
                out.append(inter)
        return out

    polys = _collect_from("M_COVR", require_catcov_1=True)
    if not polys:
        polys = _collect_from("DEPARE", require_catcov_1=False)
    if not polys:
        return GeometryCollection()
    return _extract_polygonal(make_valid(unary_union(polys)).buffer(0))


def _read_s57_layer_features(
    cell_path: Path,
    s57_layer: str,
    target_layer: str,
) -> list[tuple[Any, dict[str, Any]]]:
    """Read 2D Shapely geometries + cleaned raw-meter properties for one S-57 layer."""
    pyogrio = _configure_s57_driver()
    from shapely import force_2d, from_wkb, make_valid

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        meta, _fids, geom_wkb, field_data = pyogrio.raw.read(cell_path, layer=s57_layer)
    if geom_wkb is None or len(geom_wkb) == 0:
        return []

    field_names = list(meta["fields"])
    want_cols: list[tuple[str, list[Any]]] = []
    for wanted in ("DRVAL1", "DRVAL2", "VALDCO", "VALSOU", "DEPTH", "NATSUR", "OBJNAM"):
        if wanted in field_names:
            col = field_data[field_names.index(wanted)]
            want_cols.append((wanted, col.tolist() if hasattr(col, "tolist") else list(col)))

    geoms = force_2d(from_wkb(geom_wkb, on_invalid="fix"))
    out: list[tuple[Any, dict[str, Any]]] = []
    for i, geom in enumerate(geoms):
        if geom is None or geom.is_empty:
            continue
        raw_props = {name: vals[i] for name, vals in want_cols}
        props = clean_s57_properties(target_layer, raw_props)
        gtype = geom.geom_type
        if gtype in ("Point", "LineString"):
            out.append((geom, props))
            continue
        if gtype == "Polygon":
            if not geom.is_valid:
                geom = make_valid(geom)
                for part in _explode_by_dim(geom, want_dim=2):
                    if not part.is_empty:
                        out.append((part, props))
            else:
                out.append((geom, props))
            continue
        if not geom.is_valid:
            geom = make_valid(geom)
        for part in _explode_by_dim(geom):
            if not part.is_empty:
                out.append((part, props))
    return out


def _read_cell_layers_worker(
    args: tuple[str, tuple[tuple[str, str], ...]],
) -> dict[str, list[tuple[bytes, dict[str, Any]]]]:
    """Read requested S-57 layers from one cell in a spawn worker, returning WKB + props."""
    cell_path_str, layer_pairs = args
    from shapely import to_wkb

    cell_path = Path(cell_path_str)
    out: dict[str, list[tuple[bytes, dict[str, Any]]]] = {}
    for s57_lyr, mvt_lyr in layer_pairs:
        feats = _read_s57_layer_features(cell_path, s57_lyr, mvt_lyr)
        out[mvt_lyr] = [(to_wkb(g), p) for g, p in feats]
    return out


def _clip_feature_to_band(
    geom: Any,
    *,
    local_clip: Any,
    prep_local_clip: Any,
    prep_local_higher: Any | None,
    bbox_bounds: tuple[float, float, float, float] | None = None,
    local_higher_polys: Sequence[Any] | None = None,
    local_higher_tree: Any | None = None,
) -> list[Any]:
    """Clip a single 2D WGS84 feature strictly to its band's deduplicated clip mask."""
    from shapely import clip_by_rect, make_valid, unary_union

    dim = _geom_dim(geom)
    if dim < 0:
        return []
    if dim == 0:
        if prep_local_higher is not None and prep_local_higher.covers(geom):
            return []
        if bbox_bounds is not None:
            bw, bs, be, bn = bbox_bounds
            if not (bw <= geom.x <= be and bs <= geom.y <= bn):
                return []
        if not prep_local_clip.covers(geom):
            return []
        return [geom]

    # Fast exact short-circuits when a feature is fully covered by or disjoint from higher bands.
    if prep_local_higher is not None:
        if prep_local_higher.covers(geom):
            return []
        if not prep_local_higher.intersects(geom) and bbox_bounds is not None:
            bw, bs, be, bn = bbox_bounds
            gx0, gy0, gx1, gy1 = geom.bounds
            if gx0 >= bw and gy0 >= bs and gx1 <= be and gy1 <= bn:
                return [geom]
            if gx1 < bw or gx0 > be or gy1 < bs or gy0 > bn:
                return []
            try:
                rect_clipped = clip_by_rect(geom, bw, bs, be, bn)
                return _explode_by_dim(rect_clipped, want_dim=dim)
            except Exception:
                pass
        # Fast exact local difference: subtract only the specific higher-band footprints
        # intersecting this feature instead of intersecting a multi-hole cell mask.
        if (
            local_higher_tree is not None
            and local_higher_polys is not None
            and bbox_bounds is not None
        ):
            bw, bs, be, bn = bbox_bounds
            hit_idxs = local_higher_tree.query(geom, predicate="intersects")
            if len(hit_idxs) > 0:
                touching = [local_higher_polys[int(i)] for i in hit_idxs]
                touch_u = touching[0] if len(touching) == 1 else unary_union(touching)
                try:
                    diff = geom.difference(touch_u)
                except Exception:
                    diff = make_valid(geom).difference(make_valid(touch_u))
                if diff.is_empty:
                    return []
                dx0, dy0, dx1, dy1 = diff.bounds
                if dx0 >= bw and dy0 >= bs and dx1 <= be and dy1 <= bn:
                    return _explode_by_dim(diff, want_dim=dim)
                if dx1 < bw or dx0 > be or dy1 < bs or dy0 > bn:
                    return []
                try:
                    rect_clipped = clip_by_rect(diff, bw, bs, be, bn)
                    return _explode_by_dim(rect_clipped, want_dim=dim)
                except Exception:
                    pass

    if not prep_local_clip.intersects(geom):
        return []
    try:
        clipped = geom.intersection(local_clip)
    except Exception:
        clipped = make_valid(geom).intersection(local_clip)
    if clipped.is_empty:
        return []
    return _explode_by_dim(clipped, want_dim=dim)


def _dissolve_bucket_worker(
    args: tuple[tuple[int, int], list[Any], float, float],
) -> tuple[list[Any], list[Any]]:
    """Dissolve one spatial bucket and split interior vs border-touching polygons."""
    from shapely import make_valid, unary_union

    (bx, by), batch, cell_size, grid_size = args
    merged = unary_union(batch, grid_size=grid_size)
    clean = _extract_polygonal(make_valid(merged).buffer(0))
    margin = max(grid_size * 4.0, 100.0)
    b_xmin = bx * cell_size + margin
    b_xmax = (bx + 1) * cell_size - margin
    b_ymin = by * cell_size + margin
    b_ymax = (by + 1) * cell_size - margin
    interior_out: list[Any] = []
    border_out: list[Any] = []
    for poly in _explode_by_dim(clean, want_dim=2):
        px0, py0, px1, py1 = poly.bounds
        if px0 > b_xmin and px1 < b_xmax and py0 > b_ymin and py1 < b_ymax:
            interior_out.append(poly)
        else:
            border_out.append(poly)
    return interior_out, border_out


def _spatial_bucket_dissolve(
    geoms: Sequence[Any],
    *,
    bucket_size_m: float = 25_000.0,
    grid_size: float = 20.0,
    workers: int = 1,
) -> list[Any]:
    """Dissolve large EPSG:3857 polygon sets cleanly across hierarchical seam-free passes."""
    from shapely import make_valid, unary_union

    def _dissolve_pass(
        items: Sequence[Any], cell_size: float
    ) -> tuple[list[Any], list[Any]]:
        buckets: dict[tuple[int, int], list[Any]] = {}
        for g in items:
            if g is None or g.is_empty:
                continue
            xmin, ymin, xmax, ymax = g.bounds
            key = (
                int(math.floor(((xmin + xmax) * 0.5) / cell_size)),
                int(math.floor(((ymin + ymax) * 0.5) / cell_size)),
            )
            buckets.setdefault(key, []).append(g)

        tasks = [(key, buckets[key], cell_size, grid_size) for key in sorted(buckets.keys())]
        interior_out: list[Any] = []
        border_out: list[Any] = []
        if workers > 1 and len(tasks) >= 4 and hasattr(os, "fork"):
            mp_ctx = multiprocessing.get_context("fork")
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, mp_context=mp_ctx
            ) as ex:
                for int_b, brd_b in ex.map(_dissolve_bucket_worker, tasks):
                    interior_out.extend(int_b)
                    border_out.extend(brd_b)
        else:
            for t in tasks:
                int_b, brd_b = _dissolve_bucket_worker(t)
                interior_out.extend(int_b)
                border_out.extend(brd_b)
        return interior_out, border_out

    # Pass 1: fast 25 km buckets; Pass 2: 100 km super-buckets for border polygons;
    # Pass 3: dissolve only the remaining super-bucket border polygons.
    out, border1 = _dissolve_pass(geoms, bucket_size_m)
    if border1:
        interior2, border2 = _dissolve_pass(border1, bucket_size_m * 4.0)
        out.extend(interior2)
        if border2:
            merged_final = unary_union(border2, grid_size=grid_size)
            clean_final = _extract_polygonal(make_valid(merged_final).buffer(0))
            out.extend(_explode_by_dim(clean_final, want_dim=2))
    return out


# --- Fast Spec-Compliant MVT v2.1 Protobuf Encoder & Fork-Parallel Worker ---


def _pb_varint_into(buf: bytearray, n: int) -> None:
    if n < 0x80:
        buf.append(n)
        return
    while n >= 0x80:
        buf.append((n & 0x7F) | 0x80)
        n >>= 7
    buf.append(n)


def _pb_pack_uint32s(nums: Sequence[int]) -> bytes:
    out = bytearray()
    for n in nums:
        if n < 0x80:
            out.append(n)
        else:
            while n >= 0x80:
                out.append((n & 0x7F) | 0x80)
                n >>= 7
            out.append(n)
    return bytes(out)


def _mvt_zigzag32(v: int) -> int:
    return (v << 1) ^ (v >> 31)


def _mvt_encode_ring(
    coords: Any,
    left: float,
    bottom: float,
    scale: float,
    extent: int,
    need_cw: bool,
    cursor: tuple[int, int],
) -> tuple[list[int], tuple[int, int]] | None:
    pts: list[tuple[int, int]] = []
    px_prev: int | None = None
    py_prev: int | None = None
    for x, y in coords:
        px = round((x - left) * scale)
        py = extent - round((y - bottom) * scale)
        if px != px_prev or py != py_prev:
            pts.append((px, py))
            px_prev, py_prev = px, py
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    if len(pts) < 3:
        return None
    # Shoelace signed area in Y-down MVT screen coords:
    # > 0 => CW (MVT 2.1 exterior ring), < 0 => CCW (MVT 2.1 interior hole).
    area2 = 0
    x0, y0 = pts[-1]
    for x1, y1 in pts:
        area2 += (x0 * y1) - (x1 * y0)
        x0, y0 = x1, y1
    if area2 == 0:
        return None
    if need_cw and area2 < 0:
        pts.reverse()
    elif (not need_cw) and area2 > 0:
        pts.reverse()
    cx, cy = cursor
    cmds = [9, _mvt_zigzag32(pts[0][0] - cx), _mvt_zigzag32(pts[0][1] - cy)]
    cx, cy = pts[0]
    cmds.append(((len(pts) - 1) << 3) | 2)
    for x1, y1 in pts[1:]:
        cmds.append(_mvt_zigzag32(x1 - cx))
        cmds.append(_mvt_zigzag32(y1 - cy))
        cx, cy = x1, y1
    cmds.append(15)
    return cmds, (cx, cy)


def _encode_mvt_tile_fast(
    mvt_layers: Sequence[Mapping[str, Any]],
    *,
    left: float,
    bottom: float,
    right: float,
    top: float,
    extent: int = DEFAULT_MVT_EXTENT,
) -> bytes:
    """Encode clipped EPSG:3857 layers directly into Mapbox Vector Tile v2.1 protobuf bytes."""
    del top  # Quantization uses exact (left, bottom, scale, extent) matching Y-up -> Y-down flip
    scale = float(extent) / (right - left)
    tile_buf = bytearray()

    for lyr in mvt_layers:
        keys: list[str] = []
        key_idx: dict[str, int] = {}
        vals: list[Any] = []
        val_idx: dict[tuple[type, Any], int] = {}
        feat_blobs: list[bytes] = []

        for feat in lyr["features"]:
            geom = feat["geometry"]
            gtype = geom.geom_type
            cmds: list[int] = []
            if gtype == "Point":
                px = round((geom.x - left) * scale)
                py = extent - round((geom.y - bottom) * scale)
                cmds = [9, _mvt_zigzag32(px), _mvt_zigzag32(py)]
                ftype = 1
            elif gtype == "MultiPoint":
                pts_mp = [
                    (round((pt.x - left) * scale), extent - round((pt.y - bottom) * scale))
                    for pt in geom.geoms
                    if not pt.is_empty
                ]
                if not pts_mp:
                    continue
                cmds = [(len(pts_mp) << 3) | 1]
                cx, cy = 0, 0
                for px, py in pts_mp:
                    cmds.append(_mvt_zigzag32(px - cx))
                    cmds.append(_mvt_zigzag32(py - cy))
                    cx, cy = px, py
                ftype = 1
            elif gtype == "LineString":
                pts: list[tuple[int, int]] = []
                px_p: int | None = None
                py_p: int | None = None
                for x, y in geom.coords:
                    px = round((x - left) * scale)
                    py = extent - round((y - bottom) * scale)
                    if px != px_p or py != py_p:
                        pts.append((px, py))
                        px_p, py_p = px, py
                if len(pts) < 2:
                    continue
                cmds = [
                    9,
                    _mvt_zigzag32(pts[0][0]),
                    _mvt_zigzag32(pts[0][1]),
                    ((len(pts) - 1) << 3) | 2,
                ]
                cx, cy = pts[0]
                for x1, y1 in pts[1:]:
                    cmds.append(_mvt_zigzag32(x1 - cx))
                    cmds.append(_mvt_zigzag32(y1 - cy))
                    cx, cy = x1, y1
                ftype = 2
            elif gtype == "MultiLineString":
                cx, cy = 0, 0
                for line in geom.geoms:
                    if line.is_empty:
                        continue
                    pts_l: list[tuple[int, int]] = []
                    px_p = None
                    py_p = None
                    for coord in line.coords:
                        px = round((coord[0] - left) * scale)
                        py = extent - round((coord[1] - bottom) * scale)
                        if px != px_p or py != py_p:
                            pts_l.append((px, py))
                            px_p, py_p = px, py
                    if len(pts_l) < 2:
                        continue
                    cmds.append(9)
                    cmds.append(_mvt_zigzag32(pts_l[0][0] - cx))
                    cmds.append(_mvt_zigzag32(pts_l[0][1] - cy))
                    cx, cy = pts_l[0]
                    cmds.append(((len(pts_l) - 1) << 3) | 2)
                    for x1, y1 in pts_l[1:]:
                        cmds.append(_mvt_zigzag32(x1 - cx))
                        cmds.append(_mvt_zigzag32(y1 - cy))
                        cx, cy = x1, y1
                if not cmds:
                    continue
                ftype = 2
            elif gtype == "Polygon":
                ext_res = _mvt_encode_ring(
                    geom.exterior.coords, left, bottom, scale, extent, True, (0, 0)
                )
                if ext_res is None:
                    continue
                rcmds, cursor = ext_res
                cmds.extend(rcmds)
                for hole in geom.interiors:
                    hres = _mvt_encode_ring(
                        hole.coords, left, bottom, scale, extent, False, cursor
                    )
                    if hres is not None:
                        hcmds, cursor = hres
                        cmds.extend(hcmds)
                ftype = 3
            elif gtype == "MultiPolygon":
                cursor = (0, 0)
                for poly in geom.geoms:
                    if poly.is_empty:
                        continue
                    ext_res = _mvt_encode_ring(
                        poly.exterior.coords, left, bottom, scale, extent, True, cursor
                    )
                    if ext_res is None:
                        continue
                    rcmds, cursor = ext_res
                    cmds.extend(rcmds)
                    for hole in poly.interiors:
                        hres = _mvt_encode_ring(
                            hole.coords, left, bottom, scale, extent, False, cursor
                        )
                        if hres is not None:
                            hcmds, cursor = hres
                            cmds.extend(hcmds)
                if not cmds:
                    continue
                ftype = 3
            else:
                continue

            tags: list[int] = []
            props = feat["properties"]
            if props:
                for k in sorted(props.keys()):
                    v = props[k]
                    if v is None:
                        continue
                    ki = key_idx.get(k)
                    if ki is None:
                        ki = len(keys)
                        key_idx[k] = ki
                        keys.append(k)
                    vkey = (type(v), v)
                    vi = val_idx.get(vkey)
                    if vi is None:
                        vi = len(vals)
                        val_idx[vkey] = vi
                        vals.append(v)
                    tags.append(ki)
                    tags.append(vi)

            fb = bytearray()
            if tags:
                tb = _pb_pack_uint32s(tags)
                fb.append(0x12)
                _pb_varint_into(fb, len(tb))
                fb.extend(tb)
            fb.append(0x18)
            fb.append(ftype)
            gb = _pb_pack_uint32s(cmds)
            fb.append(0x22)
            _pb_varint_into(fb, len(gb))
            fb.extend(gb)
            feat_blobs.append(bytes(fb))

        if not feat_blobs:
            continue

        lb = bytearray()
        lb.extend(b"\x78\x02")  # version = 2 (field 15, varint)
        name_b = str(lyr["name"]).encode("utf-8")
        lb.append(0x0A)  # name (field 1, bytes)
        _pb_varint_into(lb, len(name_b))
        lb.extend(name_b)
        for fb in feat_blobs:
            lb.append(0x12)  # features (field 2, bytes)
            _pb_varint_into(lb, len(fb))
            lb.extend(fb)
        for k in keys:
            kb = k.encode("utf-8")
            lb.append(0x1A)  # keys (field 3, bytes)
            _pb_varint_into(lb, len(kb))
            lb.extend(kb)
        for v in vals:
            vb = bytearray()
            if isinstance(v, bool):
                vb.append(0x38)  # bool_value (field 7)
                vb.append(1 if v else 0)
            elif isinstance(v, int):
                vb.append(0x30)  # sint_value (field 6, zigzag)
                _pb_varint_into(vb, (v << 1) ^ (v >> 63))
            elif isinstance(v, float):
                vb.append(0x19)  # double_value (field 3, fixed64)
                vb.extend(struct.pack("<d", v))
            else:
                sb = str(v).encode("utf-8")
                vb.append(0x0A)  # string_value (field 1, bytes)
                _pb_varint_into(vb, len(sb))
                vb.extend(sb)
            lb.append(0x22)  # values (field 4, bytes)
            _pb_varint_into(lb, len(vb))
            lb.extend(vb)
        lb.append(0x28)  # extent (field 5, varint)
        _pb_varint_into(lb, extent)

        tile_buf.append(0x1A)  # Tile.layers (field 3, bytes)
        _pb_varint_into(tile_buf, len(lb))
        tile_buf.extend(lb)

    return bytes(tile_buf)


def _thin_tile_soundings(
    feats: list[tuple[Any, dict[str, Any]]],
    *,
    left: float,
    bottom: float,
    tile_width: float,
    grid_n: int,
) -> list[tuple[Any, dict[str, Any]]]:
    """Deterministically select the shoalest sounding per ``grid_n x grid_n`` tile cell."""
    if not feats:
        return []
    # Sort strictly by (VALSOU asc, x asc, y asc) so shoalest depth wins deterministically.
    ordered = sorted(
        feats,
        key=lambda item: (
            float(item[1].get("VALSOU", 1e9)),
            round(float(item[0].x), 3),
            round(float(item[0].y), 3),
        ),
    )
    kept: list[tuple[Any, dict[str, Any]]] = []
    occupied: set[tuple[int, int]] = set()
    inv_span = float(grid_n) / tile_width
    for geom, props in ordered:
        col = int(math.floor((geom.x - left) * inv_span))
        row = int(math.floor((geom.y - bottom) * inv_span))
        cell = (col, row)
        if cell in occupied:
            continue
        occupied.add(cell)
        kept.append((geom, props))
    return kept


def _encode_single_enc_tile(
    z: int,
    x: int,
    y: int,
    layer_trees: Mapping[str, Any],
    layer_features: Mapping[str, Sequence[tuple[Any, dict[str, Any]]]],
    active_layers: Sequence[str],
    *,
    simplify_px: float,
    soundg_grid_n: int | None,
    buffer_pixels: int = DEFAULT_BUFFER_PIXELS,
    extent: int = DEFAULT_MVT_EXTENT,
) -> bytes:
    """Clip projected EPSG:3857 layer features to buffered tile rect and encode GZIP MVT v2.1."""
    from shapely import clip_by_rect, make_valid
    from shapely.geometry import box

    left, bottom, right, top = tile_bounds_3857(z, x, y)
    tile_width = right - left
    buf_m = tile_width * (float(buffer_pixels) / float(extent))
    c_xmin = left - buf_m
    c_ymin = max(-EARTH_HALF_CIRCUMFERENCE, bottom - buf_m)
    c_xmax = right + buf_m
    c_ymax = min(EARTH_HALF_CIRCUMFERENCE, top + buf_m)
    clip_box = box(c_xmin, c_ymin, c_xmax, c_ymax)
    simplify_m = tile_width * (simplify_px / float(extent)) if simplify_px > 0.0 else 0.0

    mvt_layers: list[dict[str, Any]] = []
    for layer_name in active_layers:
        tree = layer_trees.get(layer_name)
        if tree is None:
            continue
        idxs = tree.query(clip_box, predicate="intersects")
        if len(idxs) == 0:
            continue
        feats_seq = layer_features[layer_name]

        if layer_name == "soundg":
            raw_pts = [feats_seq[int(idx)] for idx in sorted(int(i) for i in idxs)]
            if soundg_grid_n is not None:
                raw_pts = _thin_tile_soundings(
                    raw_pts,
                    left=left,
                    bottom=bottom,
                    tile_width=tile_width,
                    grid_n=soundg_grid_n,
                )
            encoded_pts = [
                {"geometry": g, "properties": p}
                for g, p in raw_pts
                if c_xmin <= g.x <= c_xmax and c_ymin <= g.y <= c_ymax
            ]
            if encoded_pts:
                mvt_layers.append({"name": layer_name, "features": encoded_pts})
            continue

        encoded_feats: list[dict[str, Any]] = []
        px_m = tile_width / float(extent)
        min_shoal_area = (0.05 * px_m * px_m) if (layer_name == "shoals" and z <= 7) else 0.0
        for idx in sorted(int(i) for i in idxs):
            geom, props = feats_seq[idx]
            dim = _geom_dim(geom)
            if dim == 0:
                if c_xmin <= geom.x <= c_xmax and c_ymin <= geom.y <= c_ymax:
                    encoded_feats.append({"geometry": geom, "properties": props})
                continue

            if min_shoal_area > 0.0 and geom.area < min_shoal_area:
                continue

            try:
                clipped = clip_by_rect(geom, c_xmin, c_ymin, c_xmax, c_ymax)
            except Exception:
                try:
                    clipped = make_valid(geom).intersection(clip_box)
                except Exception:
                    continue
            if clipped.is_empty:
                continue
            if simplify_m > 0.0:
                clipped = clipped.simplify(simplify_m, preserve_topology=True)
                if dim == 2 and not clipped.is_valid:
                    clipped = make_valid(clipped)
            parts = _explode_by_dim(clipped, want_dim=dim)
            for part in parts:
                if part.is_empty:
                    continue
                if min_shoal_area > 0.0 and part.area < min_shoal_area:
                    continue
                encoded_feats.append({"geometry": part, "properties": props})

        if encoded_feats:
            mvt_layers.append({"name": layer_name, "features": encoded_feats})

    if not mvt_layers:
        return b""

    raw_mvt = _encode_mvt_tile_fast(
        mvt_layers,
        left=left,
        bottom=bottom,
        right=right,
        top=top,
        extent=extent,
    )
    return gzip.compress(raw_mvt, mtime=0) if raw_mvt else b""


def _fork_encode_chunk(
    chunk: list[tuple[int, int, int]],
) -> list[tuple[int, int, int, bytes]]:
    """Worker entrypoint running in copy-on-write forked process."""
    ctx = _FORK_TILE_CONTEXT
    layer_trees = ctx["layer_trees"]
    layer_features = ctx["layer_features"]
    lowz_trees = ctx.get("lowz_trees")
    lowz_features = ctx.get("lowz_features")
    layer_zooms = ctx["layer_zooms"]
    simplify_by_z = ctx["simplify_by_z"]
    soundg_grid_by_z = ctx["soundg_grid_by_z"]
    ordered_layers = ctx["ordered_layers"]

    out: list[tuple[int, int, int, bytes]] = []
    for z, x, y in chunk:
        active = [
            lyr for lyr in ordered_layers if layer_zooms[lyr][0] <= z <= layer_zooms[lyr][1]
        ]
        use_lowz = lowz_trees is not None and z in (10, 11)
        blob = _encode_single_enc_tile(
            z,
            x,
            y,
            lowz_trees if use_lowz else layer_trees,
            lowz_features if use_lowz else layer_features,
            active,
            simplify_px=simplify_by_z.get(z, 0.0),
            soundg_grid_n=soundg_grid_by_z.get(z),
        )
        if blob:
            out.append((z, x, y, blob))
    return out


def _enumerate_candidate_tiles_3857(
    layer_features: Mapping[str, Sequence[tuple[Any, dict[str, Any]]]],
    layer_zooms: Mapping[str, tuple[int, int]],
    *,
    min_zoom: int,
    max_zoom: int,
    bbox_wgs84: tuple[float, float, float, float],
) -> list[tuple[int, int, int]]:
    """Enumerate strictly ascending Hilbert-sorted candidate tiles intersecting any active feature."""
    bw, bs, be, bn = bbox_wgs84
    all_tiles: list[tuple[int, int, int, int]] = []  # (tile_id, z, x, y)
    world_span = 2.0 * EARTH_HALF_CIRCUMFERENCE

    for z in range(min_zoom, max_zoom + 1):
        n = 1 << z
        tile_span = world_span / n
        bx_min, bx_max, by_min, by_max = bbox_to_tile_ranges(bw, bs, be, bn, z)
        occupied: set[tuple[int, int]] = set()
        for layer_name, (l_min, l_max) in layer_zooms.items():
            if not (l_min <= z <= l_max):
                continue
            for geom, _props in layer_features.get(layer_name, ()):
                gxmin, gymin, gxmax, gymax = geom.bounds
                tx0 = max(bx_min, int(math.floor((gxmin + EARTH_HALF_CIRCUMFERENCE) / tile_span)))
                tx1 = min(bx_max, int(math.floor((gxmax + EARTH_HALF_CIRCUMFERENCE) / tile_span)))
                ty0 = max(by_min, int(math.floor((EARTH_HALF_CIRCUMFERENCE - gymax) / tile_span)))
                ty1 = min(by_max, int(math.floor((EARTH_HALF_CIRCUMFERENCE - gymin) / tile_span)))
                for tx in range(tx0, tx1 + 1):
                    for ty in range(ty0, ty1 + 1):
                        occupied.add((tx, ty))
        for tx, ty in occupied:
            all_tiles.append((zxy_to_tileid(z, tx, ty), z, tx, ty))

    all_tiles.sort(key=lambda item: item[0])
    return [(z, x, y) for _tid, z, x, y in all_tiles]


def _compile_layer_map_to_pmtiles(
    out_path: Path | str,
    layer_features_3857: Mapping[str, Sequence[tuple[Any, dict[str, Any]]]],
    *,
    ordered_layers: Sequence[str],
    layer_zooms: Mapping[str, tuple[int, int]],
    simplify_by_z: Mapping[int, float],
    soundg_grid_by_z: Mapping[int, int | None],
    metadata: Mapping[str, Any],
    bounds: tuple[float, float, float, float],
    center: tuple[float, float, int],
    min_zoom: int,
    max_zoom: int,
    workers: int = 2,
) -> dict[str, Any]:
    """Index projected layer features with STRtree and compile deterministic GZIP PMTiles v3."""
    import sys
    from shapely import STRtree

    layer_trees: dict[str, Any] = {}
    for lyr in ordered_layers:
        feats = layer_features_3857.get(lyr, ())
        if feats:
            layer_trees[lyr] = STRtree([g for g, _ in feats])

    # Pre-simplify dense DEPARE polygons ONCE for z10-z11 (1 px at z11 = 4.78 m) so
    # z10-z11 tiles avoid repeatedly simplifying full-resolution harbor coastlines.
    lowz_features: dict[str, Sequence[tuple[Any, dict[str, Any]]]] | None = None
    lowz_trees: dict[str, Any] | None = None
    if min_zoom <= 11 and "depare" in layer_features_3857 and len(layer_features_3857["depare"]) > 500:
        dep_lowz: list[tuple[Any, dict[str, Any]]] = []
        for g, p in layer_features_3857["depare"]:
            if g.area < 120.0:
                continue
            sg = g.simplify(3.5, preserve_topology=True)
            if not sg.is_empty:
                dep_lowz.append((sg, p))
        lowz_features = dict(layer_features_3857)
        lowz_features["depare"] = dep_lowz
        lowz_trees = dict(layer_trees)
        if dep_lowz:
            lowz_trees["depare"] = STRtree([g for g, _ in dep_lowz])

    candidates = _enumerate_candidate_tiles_3857(
        layer_features_3857,
        layer_zooms,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        bbox_wgs84=bounds,
    )
    if not candidates:
        raise ValueError(f"No candidate tiles generated for {out_path}")

    print(
        f"[noaa_enc] tiling {Path(out_path).name}: {len(candidates)} candidate tiles "
        f"(z{min_zoom}-z{max_zoom}, workers={workers})",
        file=sys.stderr,
        flush=True,
    )

    def _tile_stream() -> Iterable[tuple[int, int, int, bytes]]:
        use_fork = workers > 1 and len(candidates) >= 8 and hasattr(os, "fork")
        done = 0
        t_tile = time.monotonic()
        if not use_fork:
            for z, x, y in candidates:
                active = [
                    lyr
                    for lyr in ordered_layers
                    if layer_zooms[lyr][0] <= z <= layer_zooms[lyr][1]
                ]
                use_lowz = lowz_trees is not None and z in (10, 11)
                blob = _encode_single_enc_tile(
                    z,
                    x,
                    y,
                    lowz_trees if use_lowz else layer_trees,
                    lowz_features if use_lowz else layer_features_3857,
                    active,
                    simplify_px=simplify_by_z.get(z, 0.0),
                    soundg_grid_n=soundg_grid_by_z.get(z),
                )
                done += 1
                if blob:
                    yield (z, x, y, blob)
            return

        _FORK_TILE_CONTEXT.clear()
        _FORK_TILE_CONTEXT.update(
            {
                "layer_trees": layer_trees,
                "layer_features": layer_features_3857,
                "lowz_trees": lowz_trees,
                "lowz_features": lowz_features,
                "layer_zooms": layer_zooms,
                "simplify_by_z": simplify_by_z,
                "soundg_grid_by_z": soundg_grid_by_z,
                "ordered_layers": list(ordered_layers),
            }
        )
        chunk_size = min(64, max(4, len(candidates) // (workers * 8)))
        chunks = [candidates[i : i + chunk_size] for i in range(0, len(candidates), chunk_size)]
        log_every = max(1, len(chunks) // 10)
        mp_ctx = multiprocessing.get_context("fork")
        try:
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, mp_context=mp_ctx
            ) as executor:
                # executor.map preserves exact ascending Hilbert chunk ordering!
                for chunk_idx, batch_results in enumerate(executor.map(_fork_encode_chunk, chunks), 1):
                    done += len(chunks[chunk_idx - 1])
                    if chunk_idx % log_every == 0 or chunk_idx == len(chunks):
                        print(
                            f"[noaa_enc]   {Path(out_path).name}: {done}/{len(candidates)} candidates "
                            f"({time.monotonic() - t_tile:.1f}s)",
                            file=sys.stderr,
                            flush=True,
                        )
                    for item in batch_results:
                        yield item
        finally:
            _FORK_TILE_CONTEXT.clear()

    result = write_pmtiles_v3_file(
        out_path,
        _tile_stream(),
        metadata=metadata,
        bounds=bounds,
        center=center,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        precompressed_gzip=True,
    )
    result["candidate_tiles"] = len(candidates)
    return result


# --- Manifest & QA Report Builders (Pure Stdlib) ---


def build_noaa_enc_manifest(
    *,
    shoals_sha256: str,
    shoals_size_bytes: int,
    detail_sha256: str,
    detail_size_bytes: int,
    shoals_source_editions: Sequence[Mapping[str, Any]],
    detail_source_editions: Sequence[Mapping[str, Any]],
    edition: str = DEFAULT_EDITION,
    published_at: str | None = None,
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
) -> dict[str, Any]:
    """Construct the #191-validated 2-asset NOAA ENC manifest (shoals z0-9 + detail z10-14)."""
    pub_ts = published_at or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = public_base_url.rstrip("/")

    common_rights = {
        "access": "public",
        "redistribution": "permitted",
        "license": NOAA_LICENSE,
        "attribution": NOAA_ATTRIBUTION,
        "display_warning": NOAA_DISPLAY_WARNING,
        "cache": NOAA_CACHE_POLICY,
    }
    common_parents = [{"id": "basemap.nautical", "edition": "2026-12-14.1"}]

    shoals_asset = {
        "id": SHOALS_ASSET_ID,
        "edition": edition,
        "title": "NOAA ENC New England Shoals (z0-z9)",
        "description": (
            "Dissolved shallow depth areas (DEPARE where DRVAL2 <= 5.5 m MLLW) compiled "
            "from NOAA Office of Coast Survey S-57 ENC cells across New England with "
            "US6 > US5 > US4 scale-band precedence and strict MLLW (DSPM_SDAT=12) filtering."
        ),
        "kind": "vector",
        "format": "pmtiles",
        "encoding": "mvt",
        "quantity": "bathymetry",
        "contains_elevation_or_depth": True,
        "delivery_mode": "hosted",
        "url": f"{base}/v1/maps/editions/{SHOALS_ASSET_ID}/{edition}/{SHOALS_FILENAME}",
        "sha256": shoals_sha256,
        "size_bytes": int(shoals_size_bytes),
        "bounds": list(NE_BOUNDS),
        "minzoom": SHOALS_MINZOOM,
        "maxzoom": SHOALS_MAXZOOM,
        "resolution": {
            "description": "z0-z9 dissolved NOAA ENC shallow depth areas (DRVAL2 <= 5.5 m below MLLW)"
        },
        "crs": "EPSG:3857",
        "units": "m",
        "nodata": None,
        "vertical_datum": dict(VERTICAL_DATUM),
        "data_kind": "static",
        "synthetic": False,
        "source_layers": list(SHOALS_LAYERS),
        "rights": dict(common_rights),
        "parents": list(common_parents),
        "source_editions": [dict(e) for e in shoals_source_editions],
        "limitations": [
            "Not for navigation. Display-only overview shoal shading (DRVAL2 <= 5.5 m MLLW) handing off cleanly at z9 -> z10 to basemap.nautical-enc-detail.",
            "Strictly filtered to MLLW (DSPM_SDAT=12) meter (DSPM_DUNI=1) cells; inland Local-datum cell US5BOSDB (DSPM_SDAT=24, Mystic River) is excluded.",
            "Raw metric attributes are preserved; clients convert depth labels to feet on demand without alternate tiles.",
        ],
    }

    detail_asset = {
        "id": DETAIL_ASSET_ID,
        "edition": edition,
        "title": "NOAA ENC New England Detailed Nautical Layers (z10-z14)",
        "description": (
            "Detailed NOAA Office of Coast Survey S-57 nautical chart vector layers "
            "(depare, drgare, depcnt, sndwav, soundg, sbdare) compiled across New England "
            "at z10-z14 with US6 > US5 > US4 overlap deduplication and raw meter MLLW attributes."
        ),
        "kind": "vector",
        "format": "pmtiles",
        "encoding": "mvt",
        "quantity": "bathymetry",
        "contains_elevation_or_depth": True,
        "delivery_mode": "hosted",
        "url": f"{base}/v1/maps/editions/{DETAIL_ASSET_ID}/{edition}/{DETAIL_FILENAME}",
        "sha256": detail_sha256,
        "size_bytes": int(detail_size_bytes),
        "bounds": list(NE_BOUNDS),
        "minzoom": DETAIL_MINZOOM,
        "maxzoom": DETAIL_MAXZOOM,
        "resolution": {
            "description": "z10-z14 NOAA ENC US6/US5/US4 harbor and coastal nautical layers in raw meters MLLW"
        },
        "crs": "EPSG:3857",
        "units": "m",
        "nodata": None,
        "vertical_datum": dict(VERTICAL_DATUM),
        "data_kind": "static",
        "synthetic": False,
        "source_layers": list(DETAIL_LAYERS),
        "rights": dict(common_rights),
        "parents": list(common_parents),
        "source_editions": [dict(e) for e in detail_source_editions],
        "limitations": [
            "Not for navigation. Display-only bathymetry and seabed layers preserving raw S-57 meters below MLLW (DRVAL1, DRVAL2, VALDCO, VALSOU, NATSUR, OBJNAM); clients convert to feet dynamically.",
            "Scale-band overlap deduplication enforces US6 > US5 > US4 M_COVR set-difference clipping with zero overlapping duplicates.",
            "Strictly filtered to MLLW (DSPM_SDAT=12) meter (DSPM_DUNI=1) cells; inland Local-datum cell US5BOSDB (DSPM_SDAT=24, Mystic River) is excluded.",
            "Soundings (soundg) use deterministic shoalest-sounding grid thinning at z12-z13 and retain 100% of compiled soundings at z14.",
        ],
    }

    return {
        "schema_version": 1,
        "manifest_id": "basemap-noaa-enc-v5-1",
        "edition": edition,
        "status": "published",
        "published_at": pub_ts,
        "catalog_revision": "v1.0.0",
        "title": "NOAA ENC Shoals and Detailed Nautical Layers (V5.1)",
        "description": (
            "Independent New England NOAA S-57 ENC shoals (z0-z9) and detailed nautical "
            "chart (z10-z14) PMTiles v3 archives preserving raw meter MLLW attributes, "
            "US6 > US5 > US4 overlap deduplication, and clean z9 -> z10 zoom handoff."
        ),
        "assets": [shoals_asset, detail_asset],
    }


def _decode_and_inspect_tile(
    archive_path: Path,
    lon: float,
    lat: float,
    z: int,
) -> dict[str, Any]:
    """Read and MVT-decode a tile at ``(lon, lat, z)`` and summarize layer feature counts."""
    import mapbox_vector_tile

    tz, tx, ty = lonlat_to_zxy(lon, lat, z)
    raw = read_pmtiles_tile(archive_path, tz, tx, ty, decompress=True)
    if not raw:
        return {"zxy": [tz, tx, ty], "present": False, "size_bytes": 0, "layers": {}}
    decoded = mapbox_vector_tile.decode(raw)
    layer_summary: dict[str, Any] = {}
    for lyr_name, lyr_obj in sorted(decoded.items()):
        feats = lyr_obj.get("features", [])
        sample_props = [f.get("properties", {}) for f in feats[:3]]
        layer_summary[lyr_name] = {
            "feature_count": len(feats),
            "sample_properties": sample_props,
        }
    return {
        "zxy": [tz, tx, ty],
        "present": True,
        "size_bytes": len(raw),
        "layers": layer_summary,
    }


# --- Full Live NOAA ENC Build Pipeline ---


def build_noaa_enc(
    shoals_output: Path | str,
    detail_output: Path | str,
    *,
    cache_dir: Path | str,
    edition: str = DEFAULT_EDITION,
    sources_path: Path | str = SOURCES_PATH,
    update_sources_pins: bool = False,
    manifest_out: Path | str | None = None,
    qa_out: Path | str | None = None,
    public_base_url: str = DEFAULT_PUBLIC_BASE_URL,
    workers: int = 2,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    """Download/compile live NOAA 5-state S-57 ENCs into shoals (z0-9) and detailed (z10-14) PMTiles."""
    import sys

    t_start = time.monotonic()
    _configure_s57_driver()
    from shapely import STRtree, clip_by_rect, make_valid, unary_union
    from shapely.geometry import box
    from shapely.prepared import prep

    shoals_path = Path(shoals_output)
    detail_path = Path(detail_output)
    cache_root = Path(cache_dir)

    # 1. Fetch & extract 5 state ENC zips + ENCProdCat.xml
    cell_map, prodcat_path, download_summary = fetch_and_extract_noaa_encs(
        cache_root,
        reuse_existing=reuse_existing,
    )
    title_map = _parse_prodcat_titles(prodcat_path)
    print(
        f"[noaa_enc] extracted {len(cell_map)} unique cells ({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )

    # 2. Audit DSID across all extracted unique cells & apply strict MLLW datum filter
    all_records: list[EncCellRecord] = []
    cell_layers: dict[str, set[str]] = {}
    for cell_id in sorted(cell_map.keys()):
        cell_path, source_zip = cell_map[cell_id]
        rec, layers = _read_cell_dsid(cell_path, source_zip, title_map)
        all_records.append(rec)
        cell_layers[cell_id] = layers

    mllw_records, excluded_non_mllw = filter_mllw_cells(all_records)
    print(
        f"[noaa_enc] audited DSID: {len(mllw_records)} MLLW included, "
        f"{len(excluded_non_mllw)} excluded ({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )

    # 3. Extract M_COVR footprints clipped to NE_BOUNDS for all valid MLLW cells
    bw, bs, be, bn = NE_BOUNDS
    bbox_wgs84 = box(*NE_BOUNDS)
    cell_footprints: dict[str, Any] = {}
    band_footprints_all: dict[str, list[Any]] = {b: [] for b in SHOALS_SCALE_PRIORITY}
    band_footprints_detail: dict[str, list[Any]] = {b: [] for b in SCALE_PRIORITY}
    band_cells: dict[str, list[EncCellRecord]] = {b: [] for b in SHOALS_SCALE_PRIORITY}

    for rec in mllw_records:
        if rec.scale_band not in band_footprints_all or rec.path is None:
            continue
        fp = _read_cell_footprint(Path(rec.path), cell_layers[rec.cell_id], bbox_wgs84)
        if fp.is_empty:
            continue
        cell_footprints[rec.cell_id] = fp
        band_footprints_all[rec.scale_band].append(fp)
        band_cells[rec.scale_band].append(rec)
        if rec.scale_band in band_footprints_detail:
            band_footprints_detail[rec.scale_band].append(fp)

    # 4. Compute exact US6 > US5 > US4 deduplication clip masks
    dedup_detail = deduplicate_scale_bands(
        bbox_wgs84, band_footprints_detail, priority=SCALE_PRIORITY
    )
    print(
        f"[noaa_enc] computed US6>US5>US4 deduplication masks ({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )

    # Verify intra-band overlaps (0 expected across US6/US5/US4) and specific cross-band pairs
    intra_band_overlaps: dict[str, int] = {}
    for band in SCALE_PRIORITY:
        c_list = [r.cell_id for r in band_cells[band]]
        g_list = [cell_footprints[cid] for cid in c_list]
        tree = STRtree(g_list) if g_list else None
        ov_count = 0
        if tree is not None:
            for i, g in enumerate(g_list):
                for j in tree.query(g, predicate="intersects"):
                    if int(j) <= i:
                        continue
                    if g.intersection(g_list[int(j)]).area > 1e-10:
                        ov_count += 1
        intra_band_overlaps[band] = ov_count

    overlap_checks: dict[str, Any] = {
        "intra_band_overlap_pairs": intra_band_overlaps,
        "band_residual_overlap_deg2": dedup_detail["residual_overlaps"],
    }
    if "US5MA1LQ" in cell_footprints and "US4MA1GF" in cell_footprints:
        fp5 = cell_footprints["US5MA1LQ"]
        fp4 = cell_footprints["US4MA1GF"]
        fp4_clipped = fp4.intersection(dedup_detail["clip_masks"]["US4"])
        overlap_checks["US5MA1LQ_over_US4MA1GF"] = {
            "winner_cell": "US5MA1LQ",
            "winner_band": "US5",
            "preempted_cell": "US4MA1GF",
            "preempted_band": "US4",
            "raw_overlap_deg2": round(float(fp4.intersection(fp5).area), 10),
            "post_clip_overlap_deg2": float(fp4_clipped.intersection(fp5).area),
        }
    if "US6ME56M" in cell_footprints:
        fp6 = cell_footprints["US6ME56M"]
        us5_under = [
            r.cell_id
            for r in band_cells["US5"]
            if cell_footprints[r.cell_id].intersects(fp6)
            and cell_footprints[r.cell_id].intersection(fp6).area > 0.0
        ]
        raw_ov = sum(float(cell_footprints[c].intersection(fp6).area) for c in us5_under)
        post_ov = sum(
            float(
                cell_footprints[c]
                .intersection(dedup_detail["clip_masks"]["US5"])
                .intersection(fp6)
                .area
            )
            for c in us5_under
        )
        overlap_checks["US6ME56M_over_US5"] = {
            "winner_cell": "US6ME56M",
            "winner_band": "US6",
            "preempted_cells": sorted(us5_under),
            "preempted_band": "US5",
            "raw_overlap_deg2": round(raw_ov, 10),
            "post_clip_overlap_deg2": float(post_ov),
        }

    # Build per-band STRtrees of higher footprints for fast local US6/US5/US4 clipping.
    def _build_higher_tree(priority_seq: Sequence[str], target_band: str) -> tuple[list[Any], Any]:
        fps: list[Any] = []
        for b in priority_seq:
            if b == target_band:
                break
            fps.extend(band_footprints_all[b])
        return fps, (STRtree(fps) if fps else None)

    # 5. Extract, deduplicate & project all detailed ENC features (US6 > US5 > US4)
    #    and shallow DEPARE (DRVAL2 <= 5.5 m) features for shoals (US6..US2).
    detail_features_3857: dict[str, list[tuple[Any, dict[str, Any]]]] = {
        lyr: [] for lyr in DETAIL_LAYERS
    }
    shoal_polys_3857: list[Any] = []
    detail_compiled_cells: list[EncCellRecord] = []
    shoals_compiled_cells: list[EncCellRecord] = []
    feature_counts_by_layer: Counter[str] = Counter()
    feature_counts_by_band: dict[str, Counter[str]] = {b: Counter() for b in SCALE_PRIORITY}

    # Empirical post-clip feature audit containers (proving duplicate_count == 0 from real data)
    compiled_depare_wgs84: dict[str, list[tuple[str, Any]]] = {b: [] for b in SCALE_PRIORITY}
    compiled_soundg_wgs84: dict[str, list[tuple[str, Any, float | None]]] = {
        b: [] for b in SCALE_PRIORITY
    }

    # Track reference feature locations for empirical tile decoding QA checks.
    ptown_samples: list[dict[str, Any]] = []
    drgare_probe_coords: tuple[float, float, str] | None = None
    sndwav_probe_coords: list[tuple[float, float, str, str]] = []

    s57_to_mvt = (
        ("DEPARE", "depare"),
        ("DRGARE", "drgare"),
        ("DEPCNT", "depcnt"),
        ("SNDWAV", "sndwav"),
        ("SOUNDG", "soundg"),
        ("SBDARE", "sbdare"),
    )

    from shapely import from_wkb

    for band in SHOALS_SCALE_PRIORITY:
        is_detail_band = band in SCALE_PRIORITY
        higher_fps, higher_tree = _build_higher_tree(SHOALS_SCALE_PRIORITY, band)
        recs_in_band = band_cells[band]
        if not recs_in_band:
            continue

        # Prepare per-cell S-57 layer read tasks; stream through spawn pool when workers > 1
        read_tasks: list[tuple[str, tuple[tuple[str, str], ...]]] = []
        for rec in recs_in_band:
            avail = cell_layers[rec.cell_id]
            wanted_pairs = tuple(
                (s57_lyr, mvt_lyr)
                for s57_lyr, mvt_lyr in (s57_to_mvt if is_detail_band else (("DEPARE", "depare"),))
                if s57_lyr in avail
            )
            read_tasks.append((str(rec.path), wanted_pairs))

        use_spawn_pool = workers > 1 and len(read_tasks) >= 8
        if use_spawn_pool:
            spawn_ctx = multiprocessing.get_context("spawn")
            pool = concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, mp_context=spawn_ctx
            )
            layer_stream: Iterable[dict[str, list[tuple[bytes, dict[str, Any]]]]] = pool.map(
                _read_cell_layers_worker, read_tasks, chunksize=4
            )
        else:
            pool = None
            layer_stream = (_read_cell_layers_worker(t) for t in read_tasks)

        try:
            for rec, raw_cell_layers in zip(recs_in_band, layer_stream):
                fp = cell_footprints[rec.cell_id]
                avail = cell_layers[rec.cell_id]

                # Build tight local higher-band tree & clip mask for this cell (all bands US6..US2).
                cell_box = box(*fp.bounds).buffer(0.005).intersection(bbox_wgs84)
                local_higher_polys: list[Any] = []
                if higher_tree is not None:
                    for hidx in higher_tree.query(cell_box, predicate="intersects"):
                        hp = higher_fps[int(hidx)]
                        if hp.intersects(cell_box):
                            local_higher_polys.append(hp)
                if local_higher_polys:
                    local_higher_u = _extract_polygonal(
                        make_valid(unary_union(local_higher_polys)).buffer(0)
                    )
                    local_clip = _extract_polygonal(
                        make_valid(cell_box.difference(local_higher_u)).buffer(0)
                    )
                    prep_higher = prep(local_higher_u)
                    local_higher_tree = STRtree(local_higher_polys)
                    has_higher_overlap = True
                else:
                    local_clip = cell_box
                    prep_higher = None
                    local_higher_tree = None
                    has_higher_overlap = False

                if local_clip.is_empty:
                    continue

                prep_clip = prep(local_clip)
                shoals_compiled_cells.append(rec)

                # Decode WKB geometries from worker for DEPARE (and detailed layers)
                depare_wkb = raw_cell_layers.get("depare", ())
                depare_feats = [(from_wkb(w), p) for w, p in depare_wkb]

                # For non-detail bands (US3/US2), extract shallow DEPARE for shoals only.
                if not is_detail_band:
                    for geom, props in depare_feats:
                        drval2 = props.get("DRVAL2")
                        if drval2 is not None and float(drval2) <= SHOALS_MAX_DRVAL2_M:
                            if not has_higher_overlap:
                                gx0, gy0, gx1, gy1 = geom.bounds
                                if gx0 >= bw and gy0 >= bs and gx1 <= be and gy1 <= bn:
                                    shoal_parts = [geom]
                                else:
                                    shoal_parts = _explode_by_dim(
                                        clip_by_rect(geom, bw, bs, be, bn), want_dim=2
                                    )
                            else:
                                shoal_parts = _clip_feature_to_band(
                                    geom,
                                    local_clip=local_clip,
                                    prep_local_clip=prep_clip,
                                    prep_local_higher=prep_higher,
                                    bbox_bounds=NE_BOUNDS,
                                    local_higher_polys=local_higher_polys,
                                    local_higher_tree=local_higher_tree,
                                )
                            for clipped in shoal_parts:
                                if _geom_dim(clipped) == 2:
                                    p3857 = _project_geom_4326_to_3857(clipped)
                                    if not p3857.is_empty:
                                        simp = p3857.simplify(10.0, preserve_topology=True)
                                        if not simp.is_empty:
                                            shoal_polys_3857.append(simp)
                    continue

                detail_compiled_cells.append(rec)

                # Detailed layers (US6 > US5 > US4); reuse clipped & projected shallow DEPARE for shoals
                for s57_lyr, mvt_lyr in s57_to_mvt:
                    if s57_lyr not in avail:
                        continue
                    feats = (
                        depare_feats
                        if s57_lyr == "DEPARE"
                        else [(from_wkb(w), p) for w, p in raw_cell_layers.get(mvt_lyr, ())]
                    )
                    for geom, props in feats:
                        if not has_higher_overlap:
                            gx0, gy0, gx1, gy1 = geom.bounds
                            if gx0 >= bw and gy0 >= bs and gx1 <= be and gy1 <= bn:
                                clipped_parts = [geom]
                            else:
                                dim = _geom_dim(geom)
                                if dim == 0:
                                    clipped_parts = (
                                        [geom] if (bw <= geom.x <= be and bs <= geom.y <= bn) else []
                                    )
                                else:
                                    clipped_parts = _explode_by_dim(
                                        clip_by_rect(geom, bw, bs, be, bn), want_dim=dim
                                    )
                        else:
                            clipped_parts = _clip_feature_to_band(
                                geom,
                                local_clip=local_clip,
                                prep_local_clip=prep_clip,
                                prep_local_higher=prep_higher,
                                bbox_bounds=NE_BOUNDS,
                                local_higher_polys=local_higher_polys,
                                local_higher_tree=local_higher_tree,
                            )
                        is_shoal_depare = (
                            mvt_lyr == "depare"
                            and props.get("DRVAL2") is not None
                            and float(props["DRVAL2"]) <= SHOALS_MAX_DRVAL2_M
                        )
                        for part in clipped_parts:
                            if mvt_lyr == "depare":
                                compiled_depare_wgs84[band].append((rec.cell_id, part))
                            elif mvt_lyr == "soundg":
                                compiled_soundg_wgs84[band].append(
                                    (rec.cell_id, part, props.get("VALSOU"))
                                )
                            p3857 = _project_geom_4326_to_3857(part)
                            if p3857.is_empty:
                                continue
                            detail_features_3857[mvt_lyr].append((p3857, props))
                            feature_counts_by_layer[mvt_lyr] += 1
                            feature_counts_by_band[band][mvt_lyr] += 1
                            if is_shoal_depare and _geom_dim(part) == 2:
                                simp = p3857.simplify(10.0, preserve_topology=True)
                                if not simp.is_empty:
                                    shoal_polys_3857.append(simp)

                            # Collect authentic Provincetown Harbor US5MA1LQ raw-meter QA samples
                            if rec.cell_id == "US5MA1LQ" and len(ptown_samples) < 40:
                                rp = part.representative_point()
                                if mvt_lyr == "soundg" and "VALSOU" in props and len(
                                    [s for s in ptown_samples if s["layer"] == "soundg"]
                                ) < 12:
                                    ptown_samples.append(
                                        {
                                            "cell_id": "US5MA1LQ",
                                            "layer": "soundg",
                                            "lon": round(float(rp.x), 6),
                                            "lat": round(float(rp.y), 6),
                                            "properties": dict(props),
                                        }
                                    )
                                elif mvt_lyr == "depare" and "DRVAL1" in props and len(
                                    [s for s in ptown_samples if s["layer"] == "depare"]
                                ) < 8:
                                    ptown_samples.append(
                                        {
                                            "cell_id": "US5MA1LQ",
                                            "layer": "depare",
                                            "lon": round(float(rp.x), 6),
                                            "lat": round(float(rp.y), 6),
                                            "properties": dict(props),
                                        }
                                    )
                                elif mvt_lyr == "depcnt" and "VALDCO" in props and len(
                                    [s for s in ptown_samples if s["layer"] == "depcnt"]
                                ) < 8:
                                    ptown_samples.append(
                                        {
                                            "cell_id": "US5MA1LQ",
                                            "layer": "depcnt",
                                            "lon": round(float(rp.x), 6),
                                            "lat": round(float(rp.y), 6),
                                            "properties": dict(props),
                                        }
                                    )
                                elif mvt_lyr == "sbdare" and "NATSUR" in props and len(
                                    [s for s in ptown_samples if s["layer"] == "sbdare"]
                                ) < 6:
                                    ptown_samples.append(
                                        {
                                            "cell_id": "US5MA1LQ",
                                            "layer": "sbdare",
                                            "lon": round(float(rp.x), 6),
                                            "lat": round(float(rp.y), 6),
                                            "properties": dict(props),
                                        }
                                    )

                            # Capture real DRGARE (prefer Cape Cod Canal US5MA1HK) & SNDWAV probe points
                            if mvt_lyr == "drgare":
                                if rec.cell_id == "US5MA1HK" and drgare_probe_coords is None:
                                    rp = part.representative_point()
                                    drgare_probe_coords = (float(rp.x), float(rp.y), rec.cell_id)
                            elif mvt_lyr == "sndwav" and rec.cell_id in (
                                "US4MA1EF",
                                "US5MA1CR",
                                "US5MA1DH",
                            ):
                                if len(sndwav_probe_coords) < 4:
                                    rp = part.representative_point()
                                    sndwav_probe_coords.append(
                                        (float(rp.x), float(rp.y), rec.cell_id, part.geom_type)
                                    )
        finally:
            if pool is not None:
                pool.shutdown(wait=True)

        print(
            f"[noaa_enc] finished band {band}: {len(band_cells[band])} cells "
            f"({time.monotonic() - t_start:.1f}s)",
            file=sys.stderr,
            flush=True,
        )

    # 5b. Genuine empirical duplicate verification across compiled US6 > US5 > US4 features
    cross_band_depare_overlaps = 0
    cross_band_soundg_overlaps = 0
    for lower_band in ("US5", "US4"):
        higher_u = dedup_detail["higher_unions"][lower_band]
        if higher_u.is_empty:
            continue
        prep_hu = prep(higher_u)
        for _cid, dgeom in compiled_depare_wgs84[lower_band]:
            if prep_hu.intersects(dgeom) and dgeom.intersection(higher_u).area > 1e-9:
                cross_band_depare_overlaps += 1
        for _cid, sgeom, _vs in compiled_soundg_wgs84[lower_band]:
            if prep_hu.covers(sgeom):
                cross_band_soundg_overlaps += 1

    # Cross-cell exact sounding coordinate+depth duplicate audit across all compiled cells
    sounding_owners: dict[tuple[float, float, float | None], str] = {}
    cross_cell_duplicate_soundings = 0
    for band in SCALE_PRIORITY:
        for cid, sgeom, valsou in compiled_soundg_wgs84[band]:
            key = (round(float(sgeom.x), 6), round(float(sgeom.y), 6), valsou)
            prev_cid = sounding_owners.get(key)
            if prev_cid is None:
                sounding_owners[key] = cid
            elif prev_cid != cid:
                cross_cell_duplicate_soundings += 1

    # Empirical pairwise DEPARE overlap check across Provincetown & Eastport overlap zones
    zone_pairwise_depare_overlaps = 0
    all_compiled_depare = [
        (cid, g)
        for b in SCALE_PRIORITY
        for cid, g in compiled_depare_wgs84[b]
    ]
    for zone_cid in ("US5MA1LQ", "US6ME56M"):
        if zone_cid not in cell_footprints:
            continue
        z_box = box(*cell_footprints[zone_cid].bounds).buffer(0.01)
        z_geoms = [g for _c, g in all_compiled_depare if g.intersects(z_box)]
        if len(z_geoms) > 1:
            z_tree = STRtree(z_geoms)
            for i, g in enumerate(z_geoms):
                for j in z_tree.query(g, predicate="intersects"):
                    ji = int(j)
                    if ji <= i:
                        continue
                    if g.intersection(z_geoms[ji]).area > 1e-9:
                        zone_pairwise_depare_overlaps += 1

    duplicate_depth_areas = (
        cross_band_depare_overlaps
        + sum(intra_band_overlaps.values())
        + zone_pairwise_depare_overlaps
    )
    duplicate_soundings = cross_band_soundg_overlaps + cross_cell_duplicate_soundings
    duplicate_count = duplicate_depth_areas + duplicate_soundings
    overlap_checks["empirical_feature_audit"] = {
        "audited_depare_features": len(all_compiled_depare),
        "audited_soundg_features": sum(len(compiled_soundg_wgs84[b]) for b in SCALE_PRIORITY),
        "cross_band_depare_overlaps": cross_band_depare_overlaps,
        "zone_pairwise_depare_overlaps": zone_pairwise_depare_overlaps,
        "cross_band_soundg_overlaps": cross_band_soundg_overlaps,
        "cross_cell_duplicate_soundings": cross_cell_duplicate_soundings,
    }
    compiled_depare_wgs84.clear()
    compiled_soundg_wgs84.clear()
    sounding_owners.clear()
    if duplicate_count != 0:
        raise RuntimeError(
            f"Empirical ENC deduplication check detected {duplicate_count} duplicate features: "
            f"{overlap_checks['empirical_feature_audit']}"
        )
    print(
        f"[noaa_enc] empirical dedup audit PASSED: 0 duplicates across "
        f"{overlap_checks['empirical_feature_audit']['audited_depare_features']} depare & "
        f"{overlap_checks['empirical_feature_audit']['audited_soundg_features']} soundg "
        f"({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )

    # Fallback probe if US5MA1HK lacked DRGARE (should never happen on live MA_ENCs)
    if drgare_probe_coords is None and detail_features_3857["drgare"]:
        g0 = detail_features_3857["drgare"][0][0].representative_point()
        lon0 = math.degrees(g0.x / EARTH_RADIUS_M)
        lat0 = math.degrees(2.0 * math.atan(math.exp(g0.y / EARTH_RADIUS_M)) - math.pi / 2.0)
        drgare_probe_coords = (lon0, lat0, "FALLBACK")

    # 6. Dissolve shoal polygons cleanly across two seam-free spatial passes
    print(
        f"[noaa_enc] dissolving {len(shoal_polys_3857)} shoal polygons ({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )
    dissolved_list = _spatial_bucket_dissolve(
        shoal_polys_3857, bucket_size_m=25_000.0, grid_size=20.0, workers=workers
    )
    shoals_parts = [(p, {}) for p in dissolved_list]
    print(
        f"[noaa_enc] dissolved into {len(shoals_parts)} shoal polygons ({time.monotonic() - t_start:.1f}s)",
        file=sys.stderr,
        flush=True,
    )
    shoals_meta = {
        "name": "NOAA ENC New England Shoals (z0-z9)",
        "description": (
            "Dissolved shallow depth areas (DEPARE where DRVAL2 <= 5.5 m MLLW) "
            "compiled from NOAA S-57 ENC cells with US6 > US5 > US4 overlap priority."
        ),
        "attribution": NOAA_ATTRIBUTION,
        "display_warning": NOAA_DISPLAY_WARNING,
        "type": "overlay",
        "format": "pbf",
        "units": "m",
        "vertical_datum": dict(VERTICAL_DATUM),
        "scale_priority": list(SCALE_PRIORITY),
        "vector_layers": _SHOALS_VECTOR_LAYERS,
    }
    shoals_write = _compile_layer_map_to_pmtiles(
        shoals_path,
        {"shoals": shoals_parts},
        ordered_layers=SHOALS_LAYERS,
        layer_zooms={"shoals": (SHOALS_MINZOOM, SHOALS_MAXZOOM)},
        simplify_by_z=SHOALS_SIMPLIFY_PX,
        soundg_grid_by_z={},
        metadata=shoals_meta,
        bounds=NE_BOUNDS,
        center=SHOALS_CENTER,
        min_zoom=SHOALS_MINZOOM,
        max_zoom=SHOALS_MAXZOOM,
        workers=workers,
    )

    # 7. Compile noaa-enc-new-england.pmtiles (z10-z14, all 6 layers)
    detail_meta = {
        "name": "NOAA ENC New England Detailed Nautical Layers (z10-z14)",
        "description": (
            "Detailed NOAA S-57 ENC nautical layers (depare, drgare, depcnt, sndwav, "
            "soundg, sbdare) compiled with US6 > US5 > US4 overlap deduplication in raw meters MLLW."
        ),
        "attribution": NOAA_ATTRIBUTION,
        "display_warning": NOAA_DISPLAY_WARNING,
        "type": "overlay",
        "format": "pbf",
        "units": "m",
        "vertical_datum": dict(VERTICAL_DATUM),
        "scale_priority": list(SCALE_PRIORITY),
        "vector_layers": _DETAIL_VECTOR_LAYERS,
    }
    detail_write = _compile_layer_map_to_pmtiles(
        detail_path,
        detail_features_3857,
        ordered_layers=DETAIL_LAYERS,
        layer_zooms=DETAIL_LAYER_ZOOMS,
        simplify_by_z=DETAIL_SIMPLIFY_PX,
        soundg_grid_by_z=SOUNDG_THIN_GRID,
        metadata=detail_meta,
        bounds=NE_BOUNDS,
        center=DETAIL_CENTER,
        min_zoom=DETAIL_MINZOOM,
        max_zoom=DETAIL_MAXZOOM,
        workers=workers,
    )

    # 8. Strict binary verification + decoded real-tile checks
    shoals_ver = verify_pmtiles(
        shoals_path,
        expected_sha256=shoals_write["sha256"],
        expected_minzoom=SHOALS_MINZOOM,
        expected_maxzoom=SHOALS_MAXZOOM,
        required_layers=SHOALS_LAYERS,
        expected_bounds=NE_BOUNDS,
        sample_tiles=[lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 8)],
        strict=True,
    )
    detail_ver = verify_pmtiles(
        detail_path,
        expected_sha256=detail_write["sha256"],
        expected_minzoom=DETAIL_MINZOOM,
        expected_maxzoom=DETAIL_MAXZOOM,
        required_layers=DETAIL_LAYERS,
        expected_bounds=NE_BOUNDS,
        sample_tiles=[
            lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 12),
            lonlat_to_zxy(PROVINCETOWN_LON, PROVINCETOWN_LAT, 14),
        ],
        strict=True,
    )

    ptown_z8 = _decode_and_inspect_tile(shoals_path, PROVINCETOWN_LON, PROVINCETOWN_LAT, 8)
    ptown_z12 = _decode_and_inspect_tile(detail_path, PROVINCETOWN_LON, PROVINCETOWN_LAT, 12)
    ptown_z14 = _decode_and_inspect_tile(detail_path, PROVINCETOWN_LON, PROVINCETOWN_LAT, 14)

    drgare_check: dict[str, Any] = {"present": False}
    if drgare_probe_coords is not None:
        dlon, dlat, dcid = drgare_probe_coords
        d_tile = _decode_and_inspect_tile(detail_path, dlon, dlat, 14)
        drgare_check = {"cell_id": dcid, "lon": round(dlon, 6), "lat": round(dlat, 6), **d_tile}

    sndwav_checks: list[dict[str, Any]] = []
    for slon, slat, scid, sgtype in sndwav_probe_coords:
        s_tile = _decode_and_inspect_tile(detail_path, slon, slat, 14)
        sndwav_checks.append(
            {
                "cell_id": scid,
                "geometry_type": sgtype,
                "lon": round(slon, 6),
                "lat": round(slat, 6),
                **s_tile,
            }
        )

    # 9. Build manifest.json & qa_report.json (privacy-safe: zero local paths or external runtime refs)
    published_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    shoals_source_editions = [r.to_source_edition() for r in shoals_compiled_cells]
    detail_source_editions = [r.to_source_edition() for r in detail_compiled_cells]

    manifest_doc = build_noaa_enc_manifest(
        shoals_sha256=shoals_write["sha256"],
        shoals_size_bytes=shoals_write["size_bytes"],
        detail_sha256=detail_write["sha256"],
        detail_size_bytes=detail_write["size_bytes"],
        shoals_source_editions=shoals_source_editions,
        detail_source_editions=detail_source_editions,
        edition=edition,
        published_at=published_ts,
        public_base_url=public_base_url,
    )

    band_counts_total = dict(sorted(Counter(r.scale_band for r in all_records).items()))
    band_counts_mllw = dict(sorted(Counter(r.scale_band for r in mllw_records).items()))

    # Note: intentionally omits top-level "schema_version" and "assets" keys so
    # manifest discovery globs never confuse qa_report.json with manifest.json.
    qa_doc: dict[str, Any] = {
        "report_type": "noaa_enc_compilation_qa",
        "generated_at": published_ts,
        "edition": edition,
        "bounds": list(NE_BOUNDS),
        "units": "m",
        "vertical_datum": dict(VERTICAL_DATUM),
        "scale_priority": list(SCALE_PRIORITY),
        "shoals_scale_priority": list(SHOALS_SCALE_PRIORITY),
        "shoals_max_drval2_m": SHOALS_MAX_DRVAL2_M,
        "duplicate_count": duplicate_count,
        "duplicate_depth_areas": duplicate_depth_areas,
        "duplicate_soundings": duplicate_soundings,
        "zoom_handoff": {
            "shoals_minzoom": SHOALS_MINZOOM,
            "shoals_maxzoom": SHOALS_MAXZOOM,
            "detail_minzoom": DETAIL_MINZOOM,
            "detail_maxzoom": DETAIL_MAXZOOM,
            "gap": DETAIL_MINZOOM - SHOALS_MAXZOOM - 1,
            "overlap": max(0, SHOALS_MAXZOOM - DETAIL_MINZOOM + 1),
        },
        "excluded_non_mllw_cells": excluded_non_mllw,
        "overlap_verification": overlap_checks,
        "cell_inventory_summary": {
            "total_unique_cells": len(all_records),
            "mllw_meter_included_cells": len(mllw_records),
            "excluded_non_mllw_count": len(excluded_non_mllw),
            "shoals_compiled_cells": len(shoals_compiled_cells),
            "detail_compiled_cells": len(detail_compiled_cells),
            "total_by_band": band_counts_total,
            "mllw_by_band": band_counts_mllw,
            "compiled_features_by_layer": dict(sorted(feature_counts_by_layer.items())),
            "compiled_features_by_band": {
                b: dict(sorted(feature_counts_by_band[b].items())) for b in SCALE_PRIORITY
            },
            "shoals_input_polygons": len(shoal_polys_3857),
            "shoals_dissolved_polygons": len(shoals_parts),
        },
        "archive_verification": {
            "shoals": {
                "asset_id": SHOALS_ASSET_ID,
                "filename": SHOALS_FILENAME,
                "size_bytes": shoals_ver["size_bytes"],
                "sha256": shoals_ver["sha256"],
                "min_zoom": shoals_ver["min_zoom"],
                "max_zoom": shoals_ver["max_zoom"],
                "bounds": shoals_ver["bounds"],
                "vector_layers": shoals_ver["vector_layers"],
                "addressed_tiles_count": shoals_ver["addressed_tiles_count"],
                "tile_contents_count": shoals_ver["tile_contents_count"],
                "root_dir_bytes": shoals_ver["root_dir_bytes"],
                "leaf_dir_count": shoals_ver["leaf_dir_count"],
                "provincetown_z8": ptown_z8,
            },
            "detail": {
                "asset_id": DETAIL_ASSET_ID,
                "filename": DETAIL_FILENAME,
                "size_bytes": detail_ver["size_bytes"],
                "sha256": detail_ver["sha256"],
                "min_zoom": detail_ver["min_zoom"],
                "max_zoom": detail_ver["max_zoom"],
                "bounds": detail_ver["bounds"],
                "vector_layers": detail_ver["vector_layers"],
                "addressed_tiles_count": detail_ver["addressed_tiles_count"],
                "tile_contents_count": detail_ver["tile_contents_count"],
                "root_dir_bytes": detail_ver["root_dir_bytes"],
                "leaf_dir_count": detail_ver["leaf_dir_count"],
                "provincetown_z12": ptown_z12,
                "provincetown_z14": ptown_z14,
                "drgare_tile_check": drgare_check,
                "sndwav_tile_checks": sndwav_checks,
            },
        },
        "samples": ptown_samples,
    }

    if manifest_out is not None:
        mp = Path(manifest_out)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(json.dumps(manifest_doc, indent=2) + "\n", encoding="utf-8")

    if qa_out is not None:
        qp = Path(qa_out)
        qp.parent.mkdir(parents=True, exist_ok=True)
        qp.write_text(json.dumps(qa_doc, indent=2) + "\n", encoding="utf-8")

    if update_sources_pins:
        sp = Path(sources_path)
        src_doc = load_sources(sp) if sp.is_file() else {}
        src_doc["catalog_metadata"] = download_summary["catalog_metadata"]
        src_doc["state_archives"] = download_summary["state_archives"]
        src_doc["unique_cell_count"] = download_summary["unique_cell_count"]
        sp.write_text(json.dumps(src_doc, indent=2) + "\n", encoding="utf-8")

    duration = round(time.monotonic() - t_start, 2)
    return {
        "ok": True,
        "duration_seconds": duration,
        "shoals": shoals_ver,
        "detail": detail_ver,
        "qa_report": qa_doc,
        "manifest": manifest_doc,
    }
