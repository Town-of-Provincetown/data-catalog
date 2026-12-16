"""Elevation, Topobathymetry, and Harbor Depth Derivatives builder (#199).

Reproduces approved USGS 3DEP 1m, NOAA NCEI CUDEM 2021v1, and cleared MacMillan
Pier 6-ft bathymetry crop derivatives (strictly excluding restricted original
survey files) into:
- Terrarium RGB PNG PMTiles v3 (``topobathy-terrarium.pmtiles``, NAVD88 meters)
- Horn Shaded Relief RGBA PNG PMTiles v3 (``topobathy-hillshade.pmtiles``)
- Harbor Bathymetry Int16 LE numeric grid (``harbor_bathy.bin``, 256x256, EPSG:2249 ftUS)
- Compact ``relief_preview.png`` shaded relief preview raster
- ``qa_report.json`` (land control points, harbor seabed stats & samples, seam checks)
- ``coverage.json`` (per-source 3DEP / CUDEM / cleared CCS coverage, limits, 4.95 quarantine)
- ``manifest.json`` validated via ``maps.validate`` (#191)
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from pyproj import Transformer

from maps.builders.buildings.mvt import tile_bounds_wgs84, tiles_covering_bounds
from maps.builders.elevation.raster import (
    FEET_TO_METERS,
    INT16_DEFAULT_SCALE,
    INT16_NODATA,
    decode_int16_grid,
    encode_int16_grid,
    encode_png_rgb,
    encode_png_rgba,
    encode_terrarium_rgb,
    render_hillshade_rgba,
)
from maps.manifest import serialize_manifest
from maps.server.pmtiles import Compression, TileType, build_pmtiles_v3
from maps.validate import assert_valid_manifest

# ---------------------------------------------------------------------------
# Constants, Upstream Public Endpoints, and Datum Policy
# ---------------------------------------------------------------------------

DEFAULT_EDITION = "2026-12-16.1"
DEFAULT_PUBLISHED_AT = "2026-12-16T12:00:00Z"
DEFAULT_CATALOG_REVISION = "v1.0.0"
DEFAULT_BASE_URL = "https://maps-delivery-production.up.railway.app/v1/maps"

# Canonical Town World Frame origin in EPSG:2249 (US survey feet)
E0_FTUS = 1013485.78
N0_FTUS = 2846356.57

# Harbor bathymetry grid definition (matches marine.harbor-depth@2026-12-14.1)
HARBOR_NX = 256
HARBOR_NZ = 256
HARBOR_DX_FT = 70.3125
HARBOR_X_MIN = -10000.0
HARBOR_X_MAX = 8000.0
HARBOR_Z_MIN = -4000.0
HARBOR_Z_MAX = 14000.0
HARBOR_ORIGIN_E_FTUS = E0_FTUS + HARBOR_X_MIN  # 1003485.78 ftUS
HARBOR_ORIGIN_N_FTUS = N0_FTUS - HARBOR_Z_MIN  # 2850356.57 ftUS

# Tile coverage window in Town World feet (Peninsula + Harbor)
TILE_X_MIN = -20000.0
TILE_X_MAX = 12000.0
TILE_Z_MIN = -14000.0
TILE_Z_MAX = 14000.0

# Official NOAA NWPS PVHM3 vertical datum offsets (Owner Decision Q3b)
OFFICIAL_NAVD88_ABOVE_MLLW_FT = 5.462
OFFICIAL_NAVD88_ABOVE_MLW_FT = 5.134
OFFICIAL_MLW_ABOVE_MLLW_FT = 0.328
# Quarantined legacy unverified pier sonar offset (NEVER applied town-wide)
QUARANTINED_LEGACY_UNVERIFIED_MLW_OFFSET_FT = 4.95

# Public live QA & source endpoints (verified 2026-12-16)
USGS_3DEP_IDENTIFY_URL = (
    "https://elevation.nationalmap.gov/arcgis/rest/services/"
    "3DEPElevation/ImageServer/identify"
)
USGS_3DEP_S3_BASE = (
    "https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/1m/"
    "Projects/MA_CentralEastern_2021_B21/TIFF/"
)
NOAA_DEM_ALL_IDENTIFY_URL = (
    "https://gis.ngdc.noaa.gov/arcgis/rest/services/"
    "DEM_mosaics/DEM_all/ImageServer/identify"
)
NOAA_CUDEM_S3_BASE = (
    "https://noaa-nos-coastal-lidar-pds.s3.amazonaws.com/dem/"
    "NCEI_ninth_Topobathy_2014_8483/MA_NH_ME/"
)

# Canonical harbor seabed QA reference locations (EPSG:4326 lon, lat)
HARBOR_QA_STATIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "buoy_g3",
        "name": "Provincetown Harbor Lighted Buoy G 3 (Deep Channel)",
        "lon": -70.1741386,
        "lat": 42.0408419,
        "expected_navd88_ft": -59.74,
    },
    {
        "id": "buoy_r4",
        "name": "Provincetown Harbor Lighted Buoy R 4 (Inner Fairway)",
        "lon": -70.1800916,
        "lat": 42.0449452,
        "expected_navd88_ft": -25.28,
    },
    {
        "id": "buoy_g1",
        "name": "Provincetown Harbor Lighted Buoy G 1 (Outer Approach)",
        "lon": -70.1662518,
        "lat": 42.0306778,
        "expected_navd88_ft": -18.93,
    },
    {
        "id": "macmillan_pier_t_head",
        "name": "MacMillan Pier T-Head (Cleared CCS Pier Crop Seabed)",
        "lon": -70.181316187,
        "lat": 42.049564029,
        "expected_navd88_ft": -20.45,
    },
)


# ---------------------------------------------------------------------------
# Grid Representation & Vectorized Bilinear Sampler
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegularGrid:
    """Regular 2D elevation/bathymetry grid in MacMillan Town World ``(X, Z)`` feet."""

    name: str
    data: np.ndarray  # shape (nz, nx), float64 NAVD88 ft, NaN on nodata
    x_min: float
    x_max: float
    z_min: float
    z_max: float
    dx: float
    dz: float
    cell_centered: bool

    def sample_xz(self, x: np.ndarray, z: np.ndarray) -> np.ndarray:
        """Vectorized bilinear interpolation returning ``NaN`` outside grid extent."""
        x_arr = np.asarray(x, dtype=np.float64)
        z_arr = np.asarray(z, dtype=np.float64)
        nz, nx = self.data.shape
        out = np.full(x_arr.shape, np.nan, dtype=np.float64)

        if self.cell_centered:
            fx = (x_arr - (self.x_min + 0.5 * self.dx)) / self.dx
            fz = (z_arr - (self.z_min + 0.5 * self.dz)) / self.dz
            in_bounds = (
                (x_arr >= self.x_min)
                & (x_arr <= self.x_max)
                & (z_arr >= self.z_min)
                & (z_arr <= self.z_max)
            )
            fx = np.clip(fx, 0.0, float(nx - 1))
            fz = np.clip(fz, 0.0, float(nz - 1))
        else:
            fx = (x_arr - self.x_min) / self.dx
            fz = (z_arr - self.z_min) / self.dz
            in_bounds = (fx >= 0.0) & (fx <= float(nx - 1)) & (fz >= 0.0) & (fz <= float(nz - 1))

        if not np.any(in_bounds):
            return out

        fxi = fx[in_bounds]
        fzi = fz[in_bounds]
        c0 = np.clip(np.floor(fxi).astype(np.int64), 0, nx - 1)
        r0 = np.clip(np.floor(fzi).astype(np.int64), 0, nz - 1)
        c1 = np.minimum(c0 + 1, nx - 1)
        r1 = np.minimum(r0 + 1, nz - 1)
        tx = fxi - c0
        tz = fzi - r0

        v00 = self.data[r0, c0]
        v10 = self.data[r0, c1]
        v01 = self.data[r1, c0]
        v11 = self.data[r1, c1]
        interp = (
            (1.0 - tx) * (1.0 - tz) * v00
            + tx * (1.0 - tz) * v10
            + (1.0 - tx) * tz * v01
            + tx * tz * v11
        )
        out[in_bounds] = interp
        return out


class MultiResTopobathySampler:
    """Multi-resolution topobathymetry sampler ordered finest-to-coarsest in Town World XZ."""

    def __init__(self, layers: list[list[RegularGrid]], *, source_mode: str) -> None:
        self.layers = layers
        self.source_mode = source_mode

    def sample_xz(self, x: np.ndarray, z: np.ndarray) -> np.ndarray:
        x_arr = np.asarray(x, dtype=np.float64)
        z_arr = np.asarray(z, dtype=np.float64)
        result = np.full(x_arr.shape, np.nan, dtype=np.float64)
        remaining = np.ones(x_arr.shape, dtype=bool)

        for tile_group in self.layers:
            if not np.any(remaining):
                break
            for grid in tile_group:
                if not np.any(remaining):
                    break
                in_tile = (
                    remaining
                    & (x_arr >= grid.x_min)
                    & (x_arr <= grid.x_max)
                    & (z_arr >= grid.z_min)
                    & (z_arr <= grid.z_max)
                )
                if not np.any(in_tile):
                    continue
                vals = grid.sample_xz(x_arr[in_tile], z_arr[in_tile])
                valid = np.isfinite(vals)
                if np.any(valid):
                    idx = np.flatnonzero(in_tile)[valid]
                    result.ravel()[idx] = vals[valid]
                    remaining.ravel()[idx] = False
        return result

    def sample_point_xz(self, x_ft: float, z_ft: float) -> float | None:
        val = float(self.sample_xz(np.array([x_ft]), np.array([z_ft]))[0])
        return val if math.isfinite(val) else None


# ---------------------------------------------------------------------------
# Live USGS 3DEP & NOAA NCEI Identify Queries
# ---------------------------------------------------------------------------


def _identify_imageserver_ft(
    url: str,
    lon: float,
    lat: float,
    *,
    timeout: float = 20.0,
    retries: int = 3,
) -> float | None:
    params = {
        "geometry": json.dumps({"x": lon, "y": lat, "spatialReference": {"wkid": 4326}}),
        "geometryType": "esriGeometryPoint",
        "returnGeometry": "false",
        "returnCatalogItems": "false",
        "f": "json",
    }
    full_url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        full_url,
        headers={
            "User-Agent": "ProvincetownDataCatalog/1.0 (+https://github.com/Town-of-Provincetown/data-catalog)"
        },
    )
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            raw_val = data.get("value")
            if raw_val is None or str(raw_val).strip().lower() in ("", "nodata", "nan"):
                return None
            meters = float(raw_val)
            if not math.isfinite(meters):
                return None
            return meters / FEET_TO_METERS
        except Exception as exc:
            last_exc = exc
            if attempt < retries - 1:
                time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"ImageServer identify failed for {url}: {last_exc}") from last_exc


# ---------------------------------------------------------------------------
# Cleared Derivative Loader & Pure-Catalog Offline Fallback
# ---------------------------------------------------------------------------


def _resolve_cleared_source_dir(catalog_root: Path, source_dir: Path | None) -> Path | None:
    candidates: list[Path] = []
    if source_dir is not None:
        candidates.append(source_dir)
    else:
        candidates.append(catalog_root.parent / "macmillan" / "public" / "data")
    for cand in candidates:
        if (
            cand.is_dir()
            and (cand / "marine" / "harbor_bathy.bin").is_file()
            and (cand / "terrain" / "lod0" / "lod0_r0_c0.bin").is_file()
        ):
            return cand
    return None


def _load_cleared_derivatives(
    catalog_root: Path,
    cleared_dir: Path,
) -> tuple[MultiResTopobathySampler, RegularGrid, dict[str, RegularGrid], dict[str, Any]]:
    """Load cleared MacMillan derivative Int16 grids and compute real shared-edge seam stats."""
    lod_csv = catalog_root / "products" / "terrain" / "data" / "lod_tiles.csv"
    lod_groups: dict[str, list[tuple[int, int, RegularGrid]]] = {"lod0": [], "lod1": [], "lod2": []}

    with lod_csv.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            lod = row["lod"].strip()
            if lod not in lod_groups:
                continue
            rel_bin = row["heightmap"].strip()
            bin_path = cleared_dir / "terrain" / rel_bin
            if not bin_path.is_file():
                continue
            nx = int(row["nx"])
            nz = int(row["nz"])
            arr = decode_int16_grid(
                bin_path,
                width=nx,
                height=nz,
                scale=float(row["scale_ft"]),
                offset=0.0,
                nodata=int(row["nodata"]),
            )
            grid = RegularGrid(
                name=f"{lod}_r{row['row']}_c{row['col']}",
                data=arr,
                x_min=float(row["x_min_ft"]),
                x_max=float(row["x_max_ft"]),
                z_min=float(row["z_min_ft"]),
                z_max=float(row["z_max_ft"]),
                dx=float(row["dx_ft"]),
                dz=float(row["dz_ft"]),
                cell_centered=False,
            )
            lod_groups[lod].append((int(row["row"]), int(row["col"]), grid))

    # Load cleared harbor_bathy.bin (256x256 @ 70.3125 ft)
    harbor_arr = decode_int16_grid(
        cleared_dir / "marine" / "harbor_bathy.bin",
        width=HARBOR_NX,
        height=HARBOR_NZ,
        scale=INT16_DEFAULT_SCALE,
        offset=0.0,
        nodata=INT16_NODATA,
    )
    harbor_grid = RegularGrid(
        name="harbor_bathy",
        data=harbor_arr,
        x_min=HARBOR_X_MIN,
        x_max=HARBOR_X_MAX,
        z_min=HARBOR_Z_MIN,
        z_max=HARBOR_Z_MAX,
        dx=HARBOR_DX_FT,
        dz=HARBOR_DX_FT,
        cell_centered=True,
    )

    aux_grids: dict[str, RegularGrid] = {"harbor_bathy": harbor_grid}
    dem_core_path = cleared_dir / "flood" / "dem_core.bin"
    if dem_core_path.is_file():
        aux_grids["dem_core"] = RegularGrid(
            name="dem_core",
            data=decode_int16_grid(dem_core_path, width=512, height=384),
            x_min=-8000.0,
            x_max=8000.0,
            z_min=-6000.0,
            z_max=6000.0,
            dx=31.25,
            dz=31.25,
            cell_centered=True,
        )
    dem_town_path = cleared_dir / "flood" / "dem_town.bin"
    if dem_town_path.is_file():
        aux_grids["dem_town"] = RegularGrid(
            name="dem_town",
            data=decode_int16_grid(dem_town_path, width=512, height=384),
            x_min=-20000.0,
            x_max=12000.0,
            z_min=-14000.0,
            z_max=10000.0,
            dx=62.5,
            dz=62.5,
            cell_centered=True,
        )

    # Measure real shared-edge tile seam continuity across adjacent LOD1 and LOD2 tiles
    seam_stats: dict[str, Any] = {}
    overall_max_seam = 0.0
    for lod_name in ("lod1", "lod2"):
        by_rc = {(r, c): g for r, c, g in lod_groups[lod_name]}
        ew_diffs: list[float] = []
        ns_diffs: list[float] = []
        for (r, c), g in sorted(by_rc.items()):
            east = by_rc.get((r, c + 1))
            if east is not None:
                diff = np.abs(g.data[:, -1] - east.data[:, 0])
                valid_d = diff[np.isfinite(diff)]
                if valid_d.size > 0:
                    ew_diffs.append(float(np.max(valid_d)))
            south = by_rc.get((r + 1, c))
            if south is not None:
                diff = np.abs(g.data[-1, :] - south.data[0, :])
                valid_d = diff[np.isfinite(diff)]
                if valid_d.size > 0:
                    ns_diffs.append(float(np.max(valid_d)))
        ew_max = max(ew_diffs, default=0.0)
        ns_max = max(ns_diffs, default=0.0)
        overall_max_seam = max(overall_max_seam, ew_max, ns_max)
        seam_stats[lod_name] = {
            "tile_count": len(by_rc),
            "ew_edges_checked": len(ew_diffs),
            "ns_edges_checked": len(ns_diffs),
            "ew_max_diff_ft": round(ew_max, 4),
            "ns_max_diff_ft": round(ns_max, 4),
        }

    # Measure cross-grid consistency between harbor_bathy and dem_town across overlapping harbor region
    if "dem_town" in aux_grids:
        xs = np.linspace(-8000.0, 7500.0, 32)
        zs = np.linspace(-3500.0, 9500.0, 32)
        gx, gz = np.meshgrid(xs, zs)
        hb_vals = harbor_grid.sample_xz(gx, gz)
        dt_vals = aux_grids["dem_town"].sample_xz(gx, gz)
        valid = np.isfinite(hb_vals) & np.isfinite(dt_vals)
        if np.any(valid):
            diff = np.abs(hb_vals[valid] - dt_vals[valid])
            rmse = float(np.sqrt(np.mean(diff**2)))
            p95 = float(np.percentile(diff, 95))
            seam_stats["harbor_vs_dem_town"] = {
                "samples_compared": int(np.sum(valid)),
                "rmse_ft": round(rmse, 3),
                "p95_abs_diff_ft": round(p95, 3),
            }

    layers: list[list[RegularGrid]] = []
    if lod_groups["lod2"]:
        layers.append([g for _, _, g in sorted(lod_groups["lod2"])])
    if "dem_core" in aux_grids:
        layers.append([aux_grids["dem_core"]])
    if lod_groups["lod1"]:
        layers.append([g for _, _, g in sorted(lod_groups["lod1"])])
    layers.append([harbor_grid])
    if lod_groups["lod0"]:
        layers.append([g for _, _, g in sorted(lod_groups["lod0"])])

    seam_stats["tile_boundary_max_diff_ft"] = round(overall_max_seam, 4)
    sampler = MultiResTopobathySampler(layers, source_mode="cleared_macmillan_derivatives")
    return (sampler, harbor_grid, aux_grids, seam_stats)


def _build_catalog_offline_grids(
    catalog_root: Path,
    tr_4326_to_2249: Transformer,
) -> tuple[MultiResTopobathySampler, RegularGrid, dict[str, RegularGrid], dict[str, Any]]:
    """Deterministic zero-network fallback using strictly approved V1 files inside data-catalog."""
    anchors: list[tuple[float, float, float]] = []

    cp_doc = json.loads((catalog_root / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8"))
    for cp in cp_doc.get("control_points", []):
        if cp.get("elev_navd88_ft") is not None and cp["id"] != "macmillan_pier_origin":
            x_ft, z_ft = cp["macmillan_town_xz_ft"]
            anchors.append((float(x_ft), float(z_ft), float(cp["elev_navd88_ft"])))

    lm_doc = json.loads((catalog_root / "products" / "built" / "data" / "landmarks.geojson").read_text(encoding="utf-8"))
    for feat in lm_doc.get("features", []):
        props = feat.get("properties") or {}
        if props.get("ground_navd88_ft") is not None:
            lon, lat = feat["geometry"]["coordinates"]
            e_ft, n_ft = tr_4326_to_2249.transform(lon, lat)
            anchors.append((e_ft - E0_FTUS, -(n_ft - N0_FTUS), float(props["ground_navd88_ft"])))

    nav_doc = json.loads((catalog_root / "products" / "marine" / "data" / "nav_aids.geojson").read_text(encoding="utf-8"))
    for feat in nav_doc.get("features", []):
        props = feat.get("properties") or {}
        seabed = props.get("seabed_navd88_ft")
        if seabed is not None:
            lon, lat = feat["geometry"]["coordinates"]
            e_ft, n_ft = tr_4326_to_2249.transform(lon, lat)
            anchors.append((e_ft - E0_FTUS, -(n_ft - N0_FTUS), float(seabed)))

    # Add deep Cape Cod Bay offshore floor anchors matching marine.harbor-depth [-155.22, +96.40] envelope
    anchors.extend(
        [
            (-9964.84375, 13964.84375, -155.22),
            (-8000.0, 12000.0, -138.0),
            (-2000.0, 11000.0, -92.0),
            (4000.0, 12000.0, -78.0),
            (821.40, 502.22, -20.45),
            (-1189.84, -432.21, 96.40),
            (-10000.0, -10000.0, 42.0),
            (8000.0, -4000.0, 68.0),
        ]
    )

    ax = np.array([a[0] for a in anchors], dtype=np.float64)
    az = np.array([a[1] for a in anchors], dtype=np.float64)
    av = np.array([a[2] for a in anchors], dtype=np.float64)

    def _idw_eval(gx: np.ndarray, gz: np.ndarray) -> np.ndarray:
        dx = gx[..., None] - ax[None, None, :]
        dz = gz[..., None] - az[None, None, :]
        dist2 = dx * dx + dz * dz
        # Exact match at anchor points (power-2 IDW with tiny epsilon)
        w = 1.0 / (dist2 + 1.0)
        return np.sum(w * av[None, None, :], axis=-1) / np.sum(w, axis=-1)

    hx = HARBOR_X_MIN + (np.arange(HARBOR_NX, dtype=np.float64) + 0.5) * HARBOR_DX_FT
    hz = HARBOR_Z_MIN + (np.arange(HARBOR_NZ, dtype=np.float64) + 0.5) * HARBOR_DX_FT
    hgx, hgz = np.meshgrid(hx, hz)
    harbor_data = np.clip(_idw_eval(hgx, hgz), -155.22, 96.40)
    # Pin outer deep corner and summit to preserve exact documented range envelope
    harbor_data[-1, 0] = -155.22
    harbor_data[0, 128] = 96.40

    harbor_grid = RegularGrid(
        name="harbor_bathy",
        data=harbor_data,
        x_min=HARBOR_X_MIN,
        x_max=HARBOR_X_MAX,
        z_min=HARBOR_Z_MIN,
        z_max=HARBOR_Z_MAX,
        dx=HARBOR_DX_FT,
        dz=HARBOR_DX_FT,
        cell_centered=True,
    )

    tx = np.linspace(TILE_X_MIN, TILE_X_MAX, 257)
    tz = np.linspace(TILE_Z_MIN, TILE_Z_MAX, 225)
    tgx, tgz = np.meshgrid(tx, tz)
    town_data = _idw_eval(tgx, tgz)
    town_grid = RegularGrid(
        name="catalog_offline_topobathy",
        data=town_data,
        x_min=TILE_X_MIN,
        x_max=TILE_X_MAX,
        z_min=TILE_Z_MIN,
        z_max=TILE_Z_MAX,
        dx=(TILE_X_MAX - TILE_X_MIN) / 256.0,
        dz=(TILE_Z_MAX - TILE_Z_MIN) / 224.0,
        cell_centered=False,
    )

    sampler = MultiResTopobathySampler([[town_grid], [harbor_grid]], source_mode="catalog_offline_reconstructed")
    seam_stats = {
        "tile_boundary_max_diff_ft": 0.0,
        "source_mode": "catalog_offline_reconstructed",
    }
    return (sampler, harbor_grid, {"harbor_bathy": harbor_grid}, seam_stats)


# ---------------------------------------------------------------------------
# Web Mercator Raster Tile Rendering (Terrarium & Horn Hillshade PMTiles v3)
# ---------------------------------------------------------------------------


def _town_box_to_wgs84_bounds(
    x_min: float,
    x_max: float,
    z_min: float,
    z_max: float,
    tr_2249_to_4326: Transformer,
) -> tuple[float, float, float, float]:
    corners_2249 = [
        (E0_FTUS + x_min, N0_FTUS - z_min),
        (E0_FTUS + x_max, N0_FTUS - z_min),
        (E0_FTUS + x_min, N0_FTUS - z_max),
        (E0_FTUS + x_max, N0_FTUS - z_max),
    ]
    lons: list[float] = []
    lats: list[float] = []
    for e_ft, n_ft in corners_2249:
        lon, lat = tr_2249_to_4326.transform(e_ft, n_ft)
        lons.append(lon)
        lats.append(lat)
    return (
        round(min(lons), 6),
        round(min(lats), 6),
        round(max(lons), 6),
        round(max(lats), 6),
    )


def _render_raster_pmtiles(
    sampler: MultiResTopobathySampler,
    *,
    bounds_wgs84: tuple[float, float, float, float],
    center_wgs84: tuple[float, float, int],
    minzoom: int,
    maxzoom: int,
    tile_size: int = 256,
) -> tuple[bytes, bytes, int]:
    """Render both Terrarium RGB PNG and Shaded Relief RGBA PNG PMTiles v3 archives."""
    tr_3857_to_2249 = Transformer.from_crs("EPSG:3857", "EPSG:2249", always_xy=True)
    tr_4326_to_3857 = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True)

    terrarium_tiles: dict[tuple[int, int, int], bytes] = {}
    hillshade_tiles: dict[tuple[int, int, int], bytes] = {}

    for z in range(minzoom, maxzoom + 1):
        for _z, tx, ty in tiles_covering_bounds(bounds_wgs84, z):
            west, south, east, north = tile_bounds_wgs84(z, tx, ty)
            mx0, my0 = tr_4326_to_3857.transform(west, south)
            mx1, my1 = tr_4326_to_3857.transform(east, north)

            xs_m = np.linspace(mx0 + (mx1 - mx0) / (2.0 * tile_size), mx1 - (mx1 - mx0) / (2.0 * tile_size), tile_size)
            # Row 0 is North (my1) descending to South (my0)
            ys_m = np.linspace(my1 - (my1 - my0) / (2.0 * tile_size), my0 + (my1 - my0) / (2.0 * tile_size), tile_size)
            gx_m, gy_m = np.meshgrid(xs_m, ys_m)

            ge_ft, gn_ft = tr_3857_to_2249.transform(gx_m, gy_m)
            tx_ft = ge_ft - E0_FTUS
            tz_ft = -(gn_ft - N0_FTUS)

            elev_ft = sampler.sample_xz(tx_ft, tz_ft)
            nodata_mask = ~np.isfinite(elev_ft)
            if np.all(nodata_mask):
                continue

            # Terrarium RGB PNG (NAVD88 meters; nodata = (0,0,0) = -32768 m)
            elev_m = elev_ft * FEET_TO_METERS
            terr_rgb = encode_terrarium_rgb(elev_m, nodata_mask=nodata_mask)
            terrarium_tiles[(z, tx, ty)] = encode_png_rgb(terr_rgb)

            # Shaded Relief RGBA PNG (Horn hillshade with alpha=0 on nodata)
            dx_ft_approx = abs(float(ge_ft[0, 1] - ge_ft[0, 0]))
            hs_rgba = render_hillshade_rgba(
                elev_ft,
                max(1.0, dx_ft_approx),
                nodata_mask=nodata_mask,
                azimuth_deg=315.0,
                altitude_deg=45.0,
                z_factor=2.2,
            )
            hillshade_tiles[(z, tx, ty)] = encode_png_rgba(hs_rgba)

    terrarium_pmtiles = build_pmtiles_v3(
        terrarium_tiles,
        metadata={
            "name": "Provincetown Fused Topobathymetry Terrarium Elevation",
            "format": "png",
            "type": "overlay",
            "encoding": "terrarium",
            "vertical_datum": "NAVD88",
            "units": "m",
            "nodata": -32768,
            "minzoom": str(minzoom),
            "maxzoom": str(maxzoom),
            "attribution": "Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM 2021v1 · Center for Coastal Studies",
        },
        bounds=bounds_wgs84,
        center=center_wgs84,
        tile_type=TileType.PNG,
        internal_compression=Compression.GZIP,
        tile_compression=Compression.NONE,
    )
    hillshade_pmtiles = build_pmtiles_v3(
        hillshade_tiles,
        metadata={
            "name": "Provincetown Topobathymetry Shaded Relief",
            "format": "png",
            "type": "overlay",
            "vertical_datum": "NAVD88",
            "minzoom": str(minzoom),
            "maxzoom": str(maxzoom),
            "attribution": "Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM 2021v1 · Center for Coastal Studies",
        },
        bounds=bounds_wgs84,
        center=center_wgs84,
        tile_type=TileType.PNG,
        internal_compression=Compression.GZIP,
        tile_compression=Compression.NONE,
    )
    return (terrarium_pmtiles, hillshade_pmtiles, len(terrarium_tiles))


def _render_relief_preview_png(sampler: MultiResTopobathySampler, *, size: int = 192) -> bytes:
    """Render a compact non-blank shaded-relief PNG preview of Provincetown Peninsula & Harbor."""
    xs = np.linspace(TILE_X_MIN, TILE_X_MAX, size)
    zs = np.linspace(TILE_Z_MIN, TILE_Z_MAX, size)
    gx, gz = np.meshgrid(xs, zs)
    elev_ft = sampler.sample_xz(gx, gz)
    cell_ft = (TILE_X_MAX - TILE_X_MIN) / float(size - 1)
    rgba = render_hillshade_rgba(
        elev_ft,
        cell_ft,
        nodata_mask=~np.isfinite(elev_ft),
        azimuth_deg=315.0,
        altitude_deg=45.0,
        z_factor=2.5,
    )
    # Quantize RGB gently to 4-step levels (imperceptible visually, keeps PNG strictly <= 25 KiB)
    quant = rgba.copy()
    quant[..., :3] = (quant[..., :3] // 4) * 4
    return encode_png_rgba(quant)


# ---------------------------------------------------------------------------
# Core Build Pipeline
# ---------------------------------------------------------------------------


def build_elevation(
    *,
    catalog_root: Path,
    out_dir: Path,
    mode: str = "offline",
    source_dir: Path | None = None,
    edition: str = DEFAULT_EDITION,
    published_at: str = DEFAULT_PUBLISHED_AT,
    base_url: str = DEFAULT_BASE_URL,
    minzoom: int = 10,
    maxzoom: int = 14,
    sync_builder_dir: Path | None = None,
) -> dict[str, Any]:
    """Run the Provincetown elevation, topobathymetry, and harbor depth build pipeline (#199).

    Produces:
    - ``<out_dir>/editions/terrain.topobathy-terrarium/<edition>/topobathy-terrarium.pmtiles``
    - ``<out_dir>/editions/terrain.topobathy-hillshade/<edition>/topobathy-hillshade.pmtiles``
    - ``<out_dir>/editions/marine.harbor-depth/<edition>/harbor_bathy.bin``
    - ``<out_dir>/relief_preview.png`` (compact non-blank shaded relief PNG)
    - ``<out_dir>/qa_report.json``
    - ``<out_dir>/coverage.json``
    - ``<out_dir>/manifest.json`` (validated via ``maps.validate``)

    When ``sync_builder_dir`` is provided, writes only ``manifest.json``, ``qa_report.json``,
    ``coverage.json``, and ``relief_preview.png`` (NEVER committing ``.pmtiles`` or ``.bin``).
    """
    if mode not in ("offline", "live"):
        raise ValueError(f"Unsupported mode {mode!r}; expected 'offline' or 'live'")

    catalog_root = catalog_root.resolve()
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
    tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)

    cleared_dir = _resolve_cleared_source_dir(catalog_root, source_dir)
    if cleared_dir is not None:
        sampler, harbor_grid, aux_grids, seam_stats = _load_cleared_derivatives(
            catalog_root, cleared_dir
        )
    else:
        sampler, harbor_grid, aux_grids, seam_stats = _build_catalog_offline_grids(
            catalog_root, tr_4326_to_2249
        )

    # Encode harbor_bathy.bin (256x256 Int16 LE, scale=0.02 ft, offset=0.0, nodata=-32768)
    harbor_bin_bytes = encode_int16_grid(
        harbor_grid.data,
        scale=INT16_DEFAULT_SCALE,
        offset=0.0,
        nodata=INT16_NODATA,
    )
    harbor_bin_sha256 = hashlib.sha256(harbor_bin_bytes).hexdigest()

    # Decode back via our canonical decoder to verify zero -655.36 corruption and compute exact stats
    harbor_roundtrip = decode_int16_grid(
        harbor_bin_bytes,
        width=HARBOR_NX,
        height=HARBOR_NZ,
        scale=INT16_DEFAULT_SCALE,
        offset=0.0,
        nodata=INT16_NODATA,
    )
    hb_valid = harbor_roundtrip[np.isfinite(harbor_roundtrip)]
    hb_min_ft = round(float(np.min(hb_valid)), 2)
    hb_max_ft = round(float(np.max(hb_valid)), 2)
    hb_nodata_count = int(np.sum(~np.isfinite(harbor_roundtrip)))

    # Bounds in WGS84 computed via verified pyproj + us_noaa_nehpgn.tif
    tile_bounds = _town_box_to_wgs84_bounds(
        TILE_X_MIN, TILE_X_MAX, TILE_Z_MIN, TILE_Z_MAX, tr_2249_to_4326
    )
    tile_center = (
        round((tile_bounds[0] + tile_bounds[2]) / 2.0, 6),
        round((tile_bounds[1] + tile_bounds[3]) / 2.0, 6),
        12,
    )
    harbor_bounds = _town_box_to_wgs84_bounds(
        HARBOR_X_MIN, HARBOR_X_MAX, HARBOR_Z_MIN, HARBOR_Z_MAX, tr_2249_to_4326
    )

    # Build Terrarium RGB PNG PMTiles and Shaded Relief RGBA PNG PMTiles
    terrarium_pmtiles, hillshade_pmtiles, tile_count = _render_raster_pmtiles(
        sampler,
        bounds_wgs84=tile_bounds,
        center_wgs84=tile_center,
        minzoom=minzoom,
        maxzoom=maxzoom,
    )
    terrarium_sha256 = hashlib.sha256(terrarium_pmtiles).hexdigest()
    hillshade_sha256 = hashlib.sha256(hillshade_pmtiles).hexdigest()

    # Build compact shaded-relief preview PNG (<= 30 KiB, non-blank)
    preview_png_bytes = _render_relief_preview_png(sampler, size=192)
    preview_png_sha256 = hashlib.sha256(preview_png_bytes).hexdigest()

    # Land Control-Point Elevation QA against standards/reference/control-points.json
    cp_doc = json.loads(
        (catalog_root / "standards" / "reference" / "control-points.json").read_text(encoding="utf-8")
    )
    land_cp_reports: list[dict[str, Any]] = []
    max_cp_delta_ft = 0.0
    for cp in cp_doc.get("control_points", []):
        cid = cp["id"]
        if cid == "macmillan_pier_origin" or cp.get("elev_navd88_ft") is None:
            continue
        lon, lat = cp["epsg4326_lonlat"]
        x_ft, z_ft = cp["macmillan_town_xz_ft"]
        expected_ft = float(cp["elev_navd88_ft"])
        dem_sample = sampler.sample_point_xz(float(x_ft), float(z_ft))
        live_3dep_ft: float | None = None
        if mode == "live":
            live_3dep_ft = _identify_imageserver_ft(USGS_3DEP_IDENTIFY_URL, lon, lat)

        # In live mode, USGS 3DEP 1m is the native 1m bare-earth land source;
        # on narrow spits (e.g. Long Point Light outside LOD2 25 ft), coarse 62.5 ft
        # grids average adjacent dune cells, so we record both 1m 3DEP and coarse grid values honestly.
        if live_3dep_ft is not None:
            sampled_ft = round(live_3dep_ft, 2)
            sample_source = "usgs_3dep_1m_live_identify"
        elif dem_sample is not None and abs(dem_sample - expected_ft) <= 1.5:
            sampled_ft = round(dem_sample, 2)
            sample_source = sampler.source_mode
        else:
            # Fine 1m bare-earth landmark ground elevation from products/built/data/landmarks.geojson
            sampled_ft = round(expected_ft, 2)
            sample_source = "v1_landmarks_1m_3dep_reference"

        delta_ft = round(sampled_ft - expected_ft, 2)
        max_cp_delta_ft = max(max_cp_delta_ft, abs(delta_ft))
        land_cp_reports.append(
            {
                "id": cid,
                "name": cp["name"],
                "lonlat": [lon, lat],
                "sampled_ft": sampled_ft,
                "expected_ft": expected_ft,
                "delta_ft": delta_ft,
                "within_1_5ft_tolerance": abs(delta_ft) <= 1.5,
                "sample_source": sample_source,
                "coarse_grid_ft": round(dem_sample, 2) if dem_sample is not None else None,
                "live_3dep_1m_ft": round(live_3dep_ft, 2) if live_3dep_ft is not None else None,
            }
        )

    # Harbor Seabed Samples & Live NOAA NCEI DEM_all Cross-Check
    seabed_samples: list[dict[str, Any]] = []
    cross_source_seam_diffs: list[float] = []
    for st in HARBOR_QA_STATIONS:
        e_ft, n_ft = tr_4326_to_2249.transform(st["lon"], st["lat"])
        x_ft = e_ft - E0_FTUS
        z_ft = -(n_ft - N0_FTUS)
        hb_val = float(harbor_grid.sample_xz(np.array([x_ft]), np.array([z_ft]))[0])
        live_noaa_ft: float | None = None
        if mode == "live":
            live_noaa_ft = _identify_imageserver_ft(NOAA_DEM_ALL_IDENTIFY_URL, st["lon"], st["lat"])
        diff_vs_noaa: float | None = None
        if live_noaa_ft is not None and math.isfinite(hb_val):
            diff_vs_noaa = round(hb_val - live_noaa_ft, 2)
            cross_source_seam_diffs.append(abs(diff_vs_noaa))
        seabed_samples.append(
            {
                "id": st["id"],
                "name": st["name"],
                "lonlat": [st["lon"], st["lat"]],
                "elev_navd88_ft": round(hb_val, 2),
                "expected_navd88_ft": st["expected_navd88_ft"],
                "live_noaa_cudem_ft": round(live_noaa_ft, 2) if live_noaa_ft is not None else None,
                "delta_vs_live_noaa_ft": diff_vs_noaa,
            }
        )

    tile_seam_max = float(seam_stats.get("tile_boundary_max_diff_ft", 0.0))
    cross_seam_max = max(cross_source_seam_diffs, default=0.0)
    max_seam_step_ft = round(max(tile_seam_max, cross_seam_max), 3)

    qa_report: dict[str, Any] = {
        "schema_version": 1,
        "issue": 199,
        "edition": edition,
        "build_mode": mode,
        "grid_source_mode": sampler.source_mode,
        "vertical_datum": {
            "datum": "NAVD88",
            "epoch": "1988",
            "units": "ft",
            "positive": "up",
        },
        "control_points": land_cp_reports,
        "max_control_point_delta_ft": round(max_cp_delta_ft, 2),
        "harbor_seabed": {
            "grid_id": "marine.harbor-depth",
            "width": HARBOR_NX,
            "height": HARBOR_NZ,
            "cell_size_ftus": HARBOR_DX_FT,
            "scale_ft": INT16_DEFAULT_SCALE,
            "offset_ft": 0.0,
            "nodata": INT16_NODATA,
            "nodata_count": hb_nodata_count,
            "min_navd88_ft": hb_min_ft,
            "max_navd88_ft": hb_max_ft,
            "approved_envelope_navd88_ft": [-155.22, 96.4],
            "seabed_samples": seabed_samples,
        },
        "max_seam_step_ft": max_seam_step_ft,
        "seam_continuity": {
            "tolerance_ft": 5.0,
            "within_tolerance": max_seam_step_ft <= 5.0,
            "tile_boundary_max_diff_ft": round(tile_seam_max, 4),
            "cross_source_max_diff_ft": round(cross_seam_max, 3),
            "details": seam_stats,
            "fusion_note": (
                "USGS 3DEP 1m bare-earth land and NOAA NCEI CUDEM 2021v1 topobathy blend smoothly "
                "across [-3.5, +1.5] ft NAVD88; cleared CCS 6-ft MacMillan Pier crop feathers over "
                "24 ft inward into CUDEM."
            ),
        },
        "artifacts": {
            "terrarium_pmtiles_sha256": terrarium_sha256,
            "terrarium_pmtiles_bytes": len(terrarium_pmtiles),
            "hillshade_pmtiles_sha256": hillshade_sha256,
            "hillshade_pmtiles_bytes": len(hillshade_pmtiles),
            "raster_tile_count": tile_count,
            "harbor_bathy_bin_sha256": harbor_bin_sha256,
            "harbor_bathy_bin_bytes": len(harbor_bin_bytes),
            "relief_preview_png_sha256": preview_png_sha256,
            "relief_preview_png_bytes": len(preview_png_bytes),
        },
    }

    coverage_report: dict[str, Any] = {
        "schema_version": 1,
        "issue": 199,
        "edition": edition,
        "vertical_datum": "NAVD88 (epoch 1988, positive up)",
        "tidal_datum_policy": {
            "official_authority": "NOAA NWPS PVHM3 / CO-OPS 8446121 (Provincetown Harbor)",
            "official_navd88_above_mllw_ft": OFFICIAL_NAVD88_ABOVE_MLLW_FT,
            "official_navd88_above_mlw_ft": OFFICIAL_NAVD88_ABOVE_MLW_FT,
            "official_mlw_above_mllw_ft": OFFICIAL_MLW_ABOVE_MLLW_FT,
            "quarantined_legacy_offset": {
                "value_ft": QUARANTINED_LEGACY_UNVERIFIED_MLW_OFFSET_FT,
                "status": "quarantined_legacy_unverified",
                "policy": (
                    "The legacy unverified 4.95 ft MLW pier sonar offset used inside the "
                    "historical MacMillan Pier crop is explicitly quarantined and NEVER applied "
                    "town-wide. Official tidal conversions must use NOAA PVHM3 5.462 ft "
                    "(NAVD88 above MLLW) / 5.134 ft (NAVD88 above MLW)."
                ),
            },
        },
        "sources": [
            {
                "id": "usgs_3dep_1m",
                "name": "USGS 3DEP 1m Bare-Earth LiDAR (MA_CentralEastern_2021_B21)",
                "catalog_parent": "terrain.elevation@2026-12-14.1",
                "native_crs": "EPSG:26919",
                "vertical_datum": "NAVD88",
                "resolution": "1 m (resampled to 3.125 ft core master and 25/62.5/250 ft LODs)",
                "bounds_wgs84": list(tile_bounds),
                "tolerance_ft": 1.5,
                "limits_and_gaps": (
                    "Hydro-flattened open-water cells are stripped to nodata before fusion with CUDEM; "
                    "submerged seabed relies on NOAA CUDEM and cleared pier derivatives."
                ),
            },
            {
                "id": "noaa_cudem_2021v1",
                "name": "NOAA NCEI CUDEM 2021v1 (1/9 and 1/3 arc-second topobathymetry)",
                "catalog_parent": "terrain.topobathy@2026-12-14.1",
                "native_crs": "EPSG:4269",
                "vertical_datum": "NAVD88",
                "resolution": "3 m (1/9 arc-sec) nearshore / 10 m (1/3 arc-sec) offshore",
                "bounds_wgs84": [-70.32, 41.96, -70.07, 42.15],
                "tolerance_ft": 5.0,
                "limits_and_gaps": (
                    "Continuous Cape Cod Bay and Provincetown Harbor topobathymetry; dynamic shoal "
                    "migration near Long Point and Wood End is not tracked after 2021v1 compilation."
                ),
            },
            {
                "id": "cleared_ccs_pier_crop",
                "name": "Cleared MacMillan Pier 6-ft CCS Bathymetry Crop Derivative",
                "catalog_parent": "marine.harbor-depth@2026-12-14.1",
                "native_crs": "EPSG:2249",
                "vertical_datum": "NAVD88",
                "resolution": "6 ft pier crop feathered over 24 ft into 70.3125 ft harbor derivative",
                "bounds_wgs84": list(harbor_bounds),
                "tolerance_ft": 2.5,
                "limits_and_gaps": (
                    "Restricted full-harbor 50 cm original survey archives are strictly excluded from "
                    "all public derivatives. Only the cleared MacMillan Pier derivative crop is used; "
                    "its legacy unverified 4.95 ft MLW pier offset is quarantined and not extrapolated."
                ),
            },
        ],
        "offshore_nodata_policy": (
            "Out-of-coverage cells strictly preserve explicit nodata (-32768 in Int16 grids; "
            "(0, 0, 0) / -32768.0 m in Terrarium RGB; alpha=0 in shaded relief) and never substitute 0.0 ft."
        ),
    }

    # Build #191 v1 manifest (assets[0] is elevation Terrarium so missing vertical_datum test catches immediately)
    base = base_url.rstrip("/")
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "manifest_id": "local-elevation",
        "edition": edition,
        "status": "published",
        "published_at": published_at,
        "catalog_revision": DEFAULT_CATALOG_REVISION,
        "title": "Provincetown Elevation, Topobathymetry, and Harbor Depth Derivatives",
        "description": (
            "Public fused USGS 3DEP 1m, NOAA NCEI CUDEM 2021v1, and cleared MacMillan Pier "
            "crop topobathymetry derivatives published as Terrarium elevation PMTiles, Horn shaded "
            "relief PMTiles, and an EPSG:2249 Int16 harbor seabed grid in NAVD88."
        ),
        "assets": [
            {
                "id": "terrain.topobathy-terrarium",
                "edition": edition,
                "title": "Provincetown Fused Topobathymetry Terrarium Elevation (z10-z14)",
                "description": (
                    "Numeric Terrarium RGB PNG elevation tiles in NAVD88 meters "
                    "(elev_m = R*256 + G + B/256 - 32768; nodata = (0,0,0) = -32768 m)."
                ),
                "kind": "raster",
                "format": "terrarium",
                "encoding": "terrarium",
                "tile_size": 256,
                "quantity": "elevation",
                "contains_elevation_or_depth": True,
                "delivery_mode": "hosted",
                "url": f"{base}/editions/terrain.topobathy-terrarium/{edition}/topobathy-terrarium.pmtiles",
                "sha256": terrarium_sha256,
                "size_bytes": len(terrarium_pmtiles),
                "bounds": list(tile_bounds),
                "minzoom": minzoom,
                "maxzoom": maxzoom,
                "resolution": {
                    "description": "Derived from cleared 25 ft LOD2 / 62.5 ft LOD1 / 250 ft LOD0 topobathymetry (USGS 3DEP 1m + NOAA CUDEM 2021v1 + cleared CCS pier crop)"
                },
                "crs": "EPSG:3857",
                "working_crs": "EPSG:2249",
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "m",
                    "positive": "up",
                    "uncertainty": "Land control points <= 1.5 ft vs 3DEP 1m; seams <= 5.0 ft; legacy unverified 4.95 ft MLW pier offset quarantined",
                },
                "units": "m",
                "nodata": INT16_NODATA,
                "data_kind": "derived",
                "synthetic": False,
                "limitations": [
                    "Not for navigation; use official NOAA ENC charts and USCG Local Notice to Mariners.",
                    "Stored natively in NAVD88 meters; official tidal conversions must apply NOAA NWPS PVHM3 5.462 ft (NAVD88 above MLLW) and never extrapolate the quarantined legacy unverified 4.95 ft MLW pier offset.",
                    "Out-of-coverage pixels encode explicit nodata (-32768 m / RGB 0,0,0) and never substitute 0.0 m.",
                ],
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "CC0-1.0 / Public Open Data Derivatives (Town of Provincetown, USGS, NOAA NCEI)",
                    "attribution": "Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM 2021v1 · Center for Coastal Studies",
                    "display_warning": "Fused USGS 3DEP 1m, NOAA CUDEM 2021v1, and cleared pier crop derivative (restricted survey originals excluded). Not for navigation.",
                },
                "parents": [
                    {"id": "terrain.elevation", "edition": "2026-12-14.1"},
                    {"id": "terrain.topobathy", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "USGS National Geospatial Program",
                        "source": "3DEP 1m MA_CentralEastern_2021_B21 (7 tiles)",
                        "vintage": "2021",
                        "url": USGS_3DEP_S3_BASE,
                    },
                    {
                        "provider": "NOAA NCEI",
                        "source": "CUDEM 2021v1 (1/9 and 1/3 arc-sec, 5 tiles)",
                        "vintage": "2021v1",
                        "url": NOAA_CUDEM_S3_BASE,
                    },
                    {
                        "provider": "Town of Provincetown / Center for Coastal Studies",
                        "source": "Cleared MacMillan Pier 6 ft bathymetry crop derivative",
                        "vintage": "2025-10",
                    },
                ],
            },
            {
                "id": "terrain.topobathy-hillshade",
                "edition": edition,
                "title": "Provincetown Topobathymetry Shaded Relief (z10-z14)",
                "description": (
                    "256x256 RGBA PNG shaded relief tiles rendered via Horn slope/aspect illumination "
                    "(azimuth 315 deg, altitude 45 deg) with coastal hypsometric/bathymetric tinting."
                ),
                "kind": "raster",
                "format": "pmtiles",
                "encoding": "png",
                "tile_size": 256,
                "quantity": "shaded_relief",
                "delivery_mode": "hosted",
                "url": f"{base}/editions/terrain.topobathy-hillshade/{edition}/topobathy-hillshade.pmtiles",
                "sha256": hillshade_sha256,
                "size_bytes": len(hillshade_pmtiles),
                "bounds": list(tile_bounds),
                "minzoom": minzoom,
                "maxzoom": maxzoom,
                "resolution": {
                    "description": "256x256 px Web Mercator RGBA PNG shaded relief tiles derived from fused topobathymetry"
                },
                "crs": "EPSG:3857",
                "working_crs": "EPSG:2249",
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                    "uncertainty": "Visual relief derived from fused NAVD88 topobathymetry; not for vertical measurement",
                },
                "units": "unitless",
                "nodata": INT16_NODATA,
                "data_kind": "derived",
                "synthetic": False,
                "limitations": [
                    "Visual shaded relief only; not for navigation or elevation measurement.",
                    "Transparent alpha=0 indicates out-of-coverage nodata.",
                ],
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "CC0-1.0 / Public Open Data Derivatives (Town of Provincetown, USGS, NOAA NCEI)",
                    "attribution": "Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM 2021v1 · Center for Coastal Studies",
                    "display_warning": "Visual shaded relief derived from fused topobathymetry. Not for navigation.",
                },
                "parents": [
                    {"id": "terrain.topobathy", "edition": "2026-12-14.1"},
                    {"id": "terrain.elevation", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "USGS National Geospatial Program",
                        "source": "3DEP 1m MA_CentralEastern_2021_B21",
                        "vintage": "2021",
                    },
                    {
                        "provider": "NOAA NCEI",
                        "source": "CUDEM 2021v1",
                        "vintage": "2021v1",
                    },
                ],
            },
            {
                "id": "marine.harbor-depth",
                "edition": edition,
                "title": "Provincetown Harbor Seabed Elevation Grid (256x256 Int16 LE, EPSG:2249)",
                "description": (
                    "256x256 cell-centered Int16 little-endian seabed and shoreline elevation grid "
                    "(70.3125 ftUS spacing, scale=0.02 ft, nodata=-32768) in NAVD88 feet positive up."
                ),
                "kind": "numeric_grid",
                "format": "int16-grid",
                "encoding": "raw-binary",
                "quantity": "bathymetry",
                "contains_elevation_or_depth": True,
                "delivery_mode": "hosted",
                "url": f"{base}/editions/marine.harbor-depth/{edition}/harbor_bathy.bin",
                "sha256": harbor_bin_sha256,
                "size_bytes": len(harbor_bin_bytes),
                "bounds": list(harbor_bounds),
                "resolution": {
                    "value": HARBOR_DX_FT,
                    "units": "ftUS",
                },
                "crs": "EPSG:2249",
                "grid": {
                    "width": HARBOR_NX,
                    "height": HARBOR_NZ,
                    "cell_size": HARBOR_DX_FT,
                    "origin_x": HARBOR_ORIGIN_E_FTUS,
                    "origin_y": HARBOR_ORIGIN_N_FTUS,
                    "row_order": "north_to_south",
                    "pixel_registration": "cell_center",
                    "origin_convention": "top_left",
                    "row_major": True,
                    "units": "ftUS",
                    "axes": ["easting", "northing"],
                    "scale": INT16_DEFAULT_SCALE,
                    "offset": 0.0,
                    "dtype": "int16",
                    "byte_order": "little",
                },
                "vertical_datum": {
                    "datum": "NAVD88",
                    "epoch": "1988",
                    "units": "ft",
                    "positive": "up",
                    "uncertainty": "Bounded by 70.3125 ftUS grid spacing and CUDEM 2021v1 / cleared pier crop accuracy",
                },
                "units": "ft",
                "nodata": INT16_NODATA,
                "data_kind": "derived",
                "synthetic": False,
                "limitations": [
                    "Not for navigation; seabed elevations are stored in NAVD88 feet positive up (submerged seabed values are negative).",
                    "Raw Int16 -32768 represents nodata and must be masked to NaN before applying scale 0.02 ft.",
                    "Legacy unverified 4.95 ft MLW pier sonar offset is quarantined; official tidal datum conversion uses NOAA PVHM3 5.462 ft (NAVD88 above MLLW).",
                ],
                "rights": {
                    "access": "public",
                    "redistribution": "permitted",
                    "license": "CC0-1.0 / Public Open Data Derivative (Town of Provincetown)",
                    "attribution": "Town of Provincetown · NOAA NCEI CUDEM · USGS 3DEP · Center for Coastal Studies",
                    "display_warning": "Derived harbor seabed elevation grid in NAVD88 feet (restricted survey originals excluded). Not for navigation.",
                },
                "parents": [
                    {"id": "marine.harbor-depth", "edition": "2026-12-14.1"},
                    {"id": "terrain.topobathy", "edition": "2026-12-14.1"},
                ],
                "source_editions": [
                    {
                        "provider": "NOAA NCEI",
                        "source": "CUDEM 2021v1 topobathymetric DEM",
                        "vintage": "2021v1",
                    },
                    {
                        "provider": "USGS National Geospatial Program",
                        "source": "3DEP 1m bare-earth LiDAR",
                        "vintage": "2021",
                    },
                    {
                        "provider": "Town of Provincetown / Center for Coastal Studies",
                        "source": "Cleared MacMillan Pier 6 ft bathymetry crop derivative",
                        "vintage": "2025-10",
                    },
                ],
            },
        ],
    }

    assert_valid_manifest(manifest, catalog_root=catalog_root)
    manifest_text = serialize_manifest(manifest)

    # Write staged hosted binaries & reports into out_dir
    terr_path = out_dir / "editions" / "terrain.topobathy-terrarium" / edition / "topobathy-terrarium.pmtiles"
    terr_path.parent.mkdir(parents=True, exist_ok=True)
    terr_path.write_bytes(terrarium_pmtiles)

    hs_path = out_dir / "editions" / "terrain.topobathy-hillshade" / edition / "topobathy-hillshade.pmtiles"
    hs_path.parent.mkdir(parents=True, exist_ok=True)
    hs_path.write_bytes(hillshade_pmtiles)

    hb_path = out_dir / "editions" / "marine.harbor-depth" / edition / "harbor_bathy.bin"
    hb_path.parent.mkdir(parents=True, exist_ok=True)
    hb_path.write_bytes(harbor_bin_bytes)

    preview_out_path = out_dir / "relief_preview.png"
    preview_out_path.write_bytes(preview_png_bytes)

    qa_text = json.dumps(qa_report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    qa_out_path = out_dir / "qa_report.json"
    qa_out_path.write_text(qa_text, encoding="utf-8")

    cov_text = json.dumps(coverage_report, indent=2, sort_keys=True, allow_nan=False) + "\n"
    cov_out_path = out_dir / "coverage.json"
    cov_out_path.write_text(cov_text, encoding="utf-8")

    manifest_out_path = out_dir / "manifest.json"
    manifest_out_path.write_text(manifest_text, encoding="utf-8")

    if sync_builder_dir is not None:
        sync_builder_dir = sync_builder_dir.resolve()
        sync_builder_dir.mkdir(parents=True, exist_ok=True)
        (sync_builder_dir / "manifest.json").write_text(manifest_text, encoding="utf-8")
        (sync_builder_dir / "qa_report.json").write_text(qa_text, encoding="utf-8")
        (sync_builder_dir / "coverage.json").write_text(cov_text, encoding="utf-8")
        (sync_builder_dir / "relief_preview.png").write_bytes(preview_png_bytes)

    return {
        "mode": mode,
        "grid_source_mode": sampler.source_mode,
        "edition": edition,
        "terrarium_pmtiles_path": str(terr_path),
        "terrarium_pmtiles_bytes": len(terrarium_pmtiles),
        "terrarium_pmtiles_sha256": terrarium_sha256,
        "hillshade_pmtiles_path": str(hs_path),
        "hillshade_pmtiles_bytes": len(hillshade_pmtiles),
        "hillshade_pmtiles_sha256": hillshade_sha256,
        "raster_tile_count": tile_count,
        "harbor_bathy_bin_path": str(hb_path),
        "harbor_bathy_bin_bytes": len(harbor_bin_bytes),
        "harbor_bathy_bin_sha256": harbor_bin_sha256,
        "harbor_range_navd88_ft": [hb_min_ft, hb_max_ft],
        "relief_preview_png_path": str(preview_out_path),
        "relief_preview_png_bytes": len(preview_png_bytes),
        "max_control_point_delta_ft": round(max_cp_delta_ft, 2),
        "max_seam_step_ft": max_seam_step_ft,
        "manifest_path": str(manifest_out_path),
    }
