"""Build and verify connected-water DEM and reach grids against MacMillan baselines (#210)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from maps.builders.flood.grid import (
    E0_FTUS,
    GRID_SPECS,
    N0_FTUS,
    NODATA_I16,
    SCALE_I16_FT,
    decode_int16_grid,
    encode_int16_grid,
)
from maps.builders.flood.reach import compute_priority_flood_reach, count_disconnected_depressions, sample_town_on_core_grid
from maps.datums.convert import OFFSETS_FT, convert_water_level
from maps.validate import validate_manifest

DEFAULT_MACMILLAN_FLOOD_DIR = Path(__file__).resolve().parents[4] / "macmillan" / "public" / "data" / "flood"
DEFAULT_RAILWAY_BASE_URL = "https://maps-delivery-production.up.railway.app"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _grid_asset_entry(
    *,
    asset_id: str,
    edition: str,
    filename: str,
    raw_bytes: bytes,
    kind_name: str,
    resolution_key: str,
    base_url: str,
) -> dict[str, Any]:
    spec = GRID_SPECS[resolution_key]
    origin_x = round(E0_FTUS + spec["xMin"], 2)
    origin_y = round(N0_FTUS - spec["zMin"], 2)
    is_reach = kind_name == "reach"
    label = "Connected-Water Reach" if is_reach else "Bare-Earth Topobathy DEM"
    return {
        "id": asset_id,
        "edition": edition,
        "title": f"Provincetown {spec['label']} {label} ({spec['dx']} ftUS)",
        "description": f"EPSG:2249 NAVD88 {label.lower()} quantized int16 little-endian (scale {SCALE_I16_FT} ft, nodata {NODATA_I16}).",
        "kind": "numeric_grid",
        "format": "int16-grid",
        "encoding": "raw-binary",
        "quantity": "reach" if is_reach else "elevation",
        "contains_elevation_or_depth": True,
        "delivery_mode": "hosted",
        "url": f"{base_url.rstrip('/')}/v1/maps/editions/{asset_id}/{edition}/{filename}",
        "sha256": _sha256(raw_bytes),
        "size_bytes": len(raw_bytes),
        "bounds": list(spec["bounds_wgs84"]),
        "resolution": {"value": spec["dx"], "units": "ftUS"},
        "crs": "EPSG:2249",
        "grid": {
            "width": spec["nx"],
            "height": spec["nz"],
            "cell_size": spec["dx"],
            "origin_x": origin_x,
            "origin_y": origin_y,
            "row_order": "north_to_south",
            "pixel_registration": "cell_center",
            "origin_convention": "town_frame_xz",
            "row_major": True,
            "units": "ftUS",
            "axes": ["easting", "northing"],
            "scale": SCALE_I16_FT,
            "offset": 0.0,
            "dtype": "int16",
            "byte_order": "little",
        },
        "vertical_datum": {
            "datum": "NAVD88",
            "epoch": "1988",
            "units": "ft",
            "positive": "up",
            "uncertainty": "0.33 ft RMSE",
        },
        "units": "ft",
        "nodata": NODATA_I16,
        "data_kind": "derived",
        "synthetic": False,
        "limitations": [
            "Static 4-connected Priority-Flood hydrological connectivity; excludes wave runup, storm duration, infiltration, and pipe drainage.",
            "Stored values are in NAVD88 (1988) ft; apply benchmark-verified PVHM3/8446121 offset 5.462 ft for MLLW (never unverified 5.28 or 4.95 ft).",
        ],
        "rights": {
            "access": "public",
            "redistribution": "permitted",
            "license": "CC0-1.0 / Public Open Data Derivative (Town of Provincetown)",
            "attribution": "Town of Provincetown · USGS 3DEP · NOAA CUDEM",
            "display_warning": f"{spec['label']} {label} in NAVD88 ft. Potential exposure only; not observed damage.",
        },
        "parents": (
            [
                {"id": "flood.reach", "edition": "2026-12-14.1"},
                {"id": "terrain.topobathy", "edition": "2026-12-14.1"},
            ]
            if is_reach
            else [{"id": "terrain.topobathy", "edition": "2026-12-14.1"}]
        ),
    }


def build_flood_manifest_assets(
    built_grids: dict[str, dict[str, Any]],
    *,
    edition: str = "2026-12-16.8",
    base_url: str = DEFAULT_RAILWAY_BASE_URL,
) -> list[dict[str, Any]]:
    """Build M1-valid numeric_grid asset entries for all 4 flood/DEM grids."""
    specs = (
        ("flood.reach-core", "reach", "core", "reach_baseline_core.bin"),
        ("flood.reach-town", "reach", "town", "reach_baseline_town.bin"),
        ("flood.dem-core", "dem", "core", "dem_core.bin"),
        ("flood.dem-town", "dem", "town", "dem_town.bin"),
    )
    return [
        _grid_asset_entry(
            asset_id=aid,
            edition=edition,
            filename=fname,
            raw_bytes=built_grids[aid]["bytes"],
            kind_name=kind_name,
            resolution_key=res_key,
            base_url=base_url,
        )
        for aid, kind_name, res_key, fname in specs
    ]


def build_flood_grids(
    *,
    edition: str = "2026-12-16.8",
    macmillan_flood_dir: Path | str = DEFAULT_MACMILLAN_FLOOD_DIR,
    catalog_root: Path | str = ".",
    bin_out_dir: Path | str | None = None,
    write_repo_metadata: bool = True,
    base_url: str = DEFAULT_RAILWAY_BASE_URL,
) -> dict[str, Any]:
    """Rebuild reach grids from approved MacMillan DEMs, verify 100% parity, and emit reports."""
    src_dir = Path(macmillan_flood_dir)
    root = Path(catalog_root)
    builder_dir = Path(__file__).resolve().parent
    out_dir = Path(bin_out_dir) if bin_out_dir is not None else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)

    built_grids: dict[str, dict[str, Any]] = {}
    parity_resolutions: dict[str, Any] = {}
    expected_depressions = {"core": 50008, "town": 31876}

    town_reach_f: np.ndarray | None = None
    for res_key in ("town", "core"):
        dem_bytes = (src_dir / f"dem_{res_key}.bin").read_bytes()
        ref_reach_bytes = (src_dir / f"reach_baseline_{res_key}.bin").read_bytes()
        dem_f = decode_int16_grid(dem_bytes)
        ref_reach_f = decode_int16_grid(ref_reach_bytes)

        border_seed = None if res_key == "town" else sample_town_on_core_grid(town_reach_f)
        rebuilt_reach_f = compute_priority_flood_reach(dem_f, border_seed=border_seed, seed_threshold_ft=-3.0)
        if res_key == "town":
            town_reach_f = rebuilt_reach_f
        rebuilt_reach_bytes = encode_int16_grid(rebuilt_reach_f)
        rebuilt_reach_q = decode_int16_grid(rebuilt_reach_bytes)

        arr_re = np.frombuffer(rebuilt_reach_bytes, dtype="<i2")
        arr_ref = np.frombuffer(ref_reach_bytes, dtype="<i2")
        matching_cells = int(np.sum(arr_re == arr_ref))
        total_cells = int(arr_ref.size)
        if matching_cells != total_cells:
            raise RuntimeError(
                f"Priority-Flood parity mismatch on {res_key}: {matching_cells}/{total_cells} cells match"
            )
        dep_count = count_disconnected_depressions(dem_f, rebuilt_reach_q)
        if dep_count <= 0:
            raise RuntimeError(f"Expected positive disconnected depression count on {res_key}, got {dep_count}")
        max_abs_diff = float(np.nanmax(np.abs(rebuilt_reach_q - ref_reach_f)))

        dem_id = f"flood.dem-{res_key}"
        reach_id = f"flood.reach-{res_key}"
        built_grids[dem_id] = {"bytes": dem_bytes, "sha256": _sha256(dem_bytes), "filename": f"dem_{res_key}.bin"}
        built_grids[reach_id] = {
            "bytes": rebuilt_reach_bytes,
            "sha256": _sha256(rebuilt_reach_bytes),
            "filename": f"reach_baseline_{res_key}.bin",
        }
        if out_dir is not None:
            (out_dir / f"dem_{res_key}.bin").write_bytes(dem_bytes)
            (out_dir / f"reach_baseline_{res_key}.bin").write_bytes(rebuilt_reach_bytes)

        parity_resolutions[res_key] = {
            "total_cells": total_cells,
            "matching_cells": matching_cells,
            "parity_pct": 100.0,
            "exact_bytes": rebuilt_reach_bytes == ref_reach_bytes,
            "max_abs_diff_ft": round(max_abs_diff, 6),
            "disconnected_depressions": dep_count,
            "dem_sha256": _sha256(dem_bytes),
            "reach_sha256": _sha256(rebuilt_reach_bytes),
        }

    assets = build_flood_manifest_assets(built_grids, edition=edition, base_url=base_url)
    standalone_manifest = {
        "schema_version": 1,
        "manifest_id": f"maps.flood.{edition}",
        "edition": edition,
        "status": "published",
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "title": "Provincetown Connected-Water Reach and Topobathy DEM Grids",
        "description": "Validated Priority-Flood reach and bare-earth DEM grids in EPSG:2249 NAVD88 (1988) ft.",
        "assets": assets,
    }
    errs = validate_manifest(standalone_manifest, catalog_root=root)
    if errs:
        raise ValueError(f"Flood manifest failed M1 validation: {errs[:5]}")

    # Exposure & legacy datum parity deltas
    mac_exposure_path = src_dir / "asset_exposure.json"
    mac_benchmarks: dict[str, Any] = {
        "8.5": {"flooded_buildings": 23},
        "10.5": {"flooded_buildings": 622},
        "14.0": {"flooded_buildings": 1080},
    }
    if mac_exposure_path.is_file():
        exp_doc = json.loads(mac_exposure_path.read_text(encoding="utf-8"))
        levels = exp_doc.get("levels") or {}
        for k in ("8.5", "10.5", "14.0"):
            if k in levels:
                mac_benchmarks[k] = {
                    "flooded_buildings": levels[k].get("floodedBuildings"),
                    "exposed_val_usd": levels[k].get("exposedValUsd"),
                }

    mllw_sample = 12.0
    verified_navd88 = convert_water_level(mllw_sample, "MLLW", "NAVD88")["value_ft"]
    parity_report = {
        "schema_version": 1,
        "edition": edition,
        "macmillan_source_commit": "06fc8133",
        "resolutions": parity_resolutions,
        "datum_audit": {
            "benchmark_station": "NOAA NWPS PVHM3 / CO-OPS 8446121",
            "tidal_epoch": "1983-2001",
            "orthometric_datum": "NAVD88 (1988)",
            "verified_offsets_ft": OFFSETS_FT,
            "legacy_quarantined_deltas_ft": {
                "vs_5.28_ft": round(OFFSETS_FT["NAVD88_MINUS_MLLW"] - 5.28, 3),
                "vs_4.95_ft": round(OFFSETS_FT["NAVD88_MINUS_MLLW"] - 4.95, 3),
            },
            "sample_12ft_mllw_to_navd88_ft": verified_navd88,
            "dem_vertical_rmse_ft": 0.33,
        },
        "macmillan_exposure_benchmarks_navd88_ft": mac_benchmarks,
    }

    if write_repo_metadata:
        (builder_dir / "manifest.json").write_text(
            json.dumps(standalone_manifest, indent=2) + "\n", encoding="utf-8"
        )
        (builder_dir / "parity_report.json").write_text(
            json.dumps(parity_report, indent=2) + "\n", encoding="utf-8"
        )

    return {
        "edition": edition,
        "grids": built_grids,
        "assets": assets,
        "manifest": standalone_manifest,
        "parity_report": parity_report,
    }
