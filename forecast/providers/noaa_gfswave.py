"""NOAA WAVEWATCH III / GFS-Wave operational wave and swell ingestor (atlocn.0p16 + global.0p25)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from .common import (
    ProviderFetchError,
    decode_grib2_message,
    fetch_noaa_idx_messages,
    fetch_text,
    head_ok,
    parse_noaa_idx,
    sample_regular_ll,
)
from .wave_builder import build_wave_run_bundle

GFS_S3_BASE = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
DEFAULT_STEPS = list(range(0, 49, 3))
WANTED_KEYS = {
    "HTSGW:surface",
    "PERPW:surface",
    "DIRPW:surface",
    "WVHGT:surface",
    "WVPER:surface",
    "WVDIR:surface",
    "SWELL:1 in sequence",
    "SWPER:1 in sequence",
    "SWDIR:1 in sequence",
}


def _wave_urls(run_dt: datetime, grid_name: str, step_h: int) -> tuple[str, str]:
    ymd = run_dt.strftime("%Y%m%d")
    cyc = run_dt.strftime("%H")
    grib = f"{GFS_S3_BASE}/gfs.{ymd}/{cyc}/wave/gridded/gfswave.t{cyc}z.{grid_name}.f{step_h:03d}.grib2"
    return grib, f"{grib}.idx"


def find_latest_complete_run(
    *,
    now: datetime | None = None,
    steps_hours: list[int] | None = None,
    lookback_cycles: int = 4,
) -> datetime:
    steps = steps_hours or DEFAULT_STEPS
    cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    aligned_hour = (cur.hour // 6) * 6
    candidate = cur.replace(hour=aligned_hour, minute=0, second=0, microsecond=0)
    for _ in range(lookback_cycles):
        _, idx_atl = _wave_urls(candidate, "atlocn.0p16", steps[-1])
        _, idx_glb = _wave_urls(candidate, "global.0p25", steps[-1])
        if head_ok(idx_atl, rate_limit_key="noaa_gfswave") and head_ok(idx_glb, rate_limit_key="noaa_gfswave"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete NOAA GFS-Wave run found within lookback window")


def _fetch_grid_step_sampler(run_dt: datetime, grid_name: str, step_h: int) -> tuple[Any, str]:
    grib_url, idx_url = _wave_urls(run_dt, grid_name, step_h)
    idx_entries = parse_noaa_idx(fetch_text(idx_url, rate_limit_key="noaa_gfswave"))
    msgs = fetch_noaa_idx_messages(grib_url, idx_entries, WANTED_KEYS, rate_limit_key="noaa_gfswave")
    if "HTSGW:surface" not in msgs:
        raise ProviderFetchError(f"Missing HTSGW in GFS-Wave {grid_name} f{step_h:03d}")

    dec = {k: decode_grib2_message(raw) for k, raw in msgs.items()}
    base = dec["HTSGW:surface"]
    expected_date = int(run_dt.strftime("%Y%m%d"))
    expected_time = int(run_dt.strftime("%H%M"))
    if base["meta"]["dataDate"] != expected_date or base["meta"]["dataTime"] != expected_time:
        raise ProviderFetchError(f"Mixed GFS-Wave run date/time in {grid_name} f{step_h:03d}")

    lons, lats = base["lons"], base["lats"]
    grids = {k: v["grid"] for k, v in dec.items()}
    lon_min, lon_max = float(lons[0]), float(lons[-1])
    lat_min, lat_max = float(lats[0]), float(lats[-1])

    def sampler(tlons: np.ndarray, tlats: np.ndarray) -> dict[str, Any]:
        in_dom = (tlons >= lon_min - 0.25) & (tlons <= lon_max + 0.25) & (tlats >= lat_min - 0.25) & (tlats <= lat_max + 0.25)

        def s(key: str) -> np.ndarray | None:
            if key not in grids:
                return None
            arr = sample_regular_ll(lons, lats, grids[key], tlons, tlats, mode="nearest")
            return np.where(in_dom, arr, np.nan)

        return {
            "in_domain": in_dom,
            "swh": s("HTSGW:surface"),
            "per": s("PERPW:surface"),
            "dir": s("DIRPW:surface"),
            "ww_h": s("WVHGT:surface"),
            "ww_p": s("WVPER:surface"),
            "ww_d": s("WVDIR:surface"),
            "sw_h": s("SWELL:1 in sequence"),
            "sw_p": s("SWPER:1 in sequence"),
            "sw_d": s("SWDIR:1 in sequence"),
        }

    return sampler, grib_url


def fetch_wave_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, dict[int, str]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=5))
    expires_dt = chosen_run + timedelta(hours=13)

    atl_samplers: dict[int, Any] = {}
    glb_samplers: dict[int, Any] = {}
    urls: dict[str, dict[int, str]] = {"atlocn.0p16": {}, "global.0p25": {}}

    for h in steps:
        atl_s, atl_u = _fetch_grid_step_sampler(chosen_run, "atlocn.0p16", h)
        glb_s, glb_u = _fetch_grid_step_sampler(chosen_run, "global.0p25", h)
        atl_samplers[h] = atl_s
        glb_samplers[h] = glb_s
        urls["atlocn.0p16"][h] = atl_u
        urls["global.0p25"][h] = glb_u
        print(f"  [gfswave] decoded step +{h}h (atlocn.0p16 + global.0p25)", flush=True)

    region_step_samplers = {
        "harbor": atl_samplers,
        "cape-cod-bay": atl_samplers,
        "new-england": atl_samplers,
        "northeast": atl_samplers,
        "north-atlantic": glb_samplers,
    }

    manifest, subsets = build_wave_run_bundle(
        dataset="forecast.waves.gfswave",
        model="NOAA WAVEWATCH III (GFS-Wave)",
        model_id="gfswave",
        provider="NOAA National Centers for Environmental Prediction (NCEP)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        region_step_samplers=region_step_samplers,
        domain_bbox_wgs84=(-180.0, -90.0, 180.0, 90.0),
        native_crs="EPSG:4326",
        resolution="0.16 deg NW Atlantic (atlocn.0p16, ~18 km) for Harbor-Northeast; 0.25 deg Global (global.0p25) for North Atlantic",
        horizon_hours=48,
        cycle_hours=6,
        period_measure="primary_wave_mean_period (PERPW); wind wave mean period (WVPER); primary swell mean period (SWPER)",
        partitions_available={"total_sea": True, "wind_waves": True, "swell": True},
        catalog_record_id="forecast.waves.gfswave",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{GFS_S3_BASE}/gfs.{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}/wave/gridded/"],
        recipe="forecast.providers.noaa_gfswave",
        license_str="U.S. Government public domain (17 U.S.C. 105)",
        attribution="NOAA NCEP Global Forecast System Wave (WAVEWATCH III)",
        redistribution="permitted",
        limitations=[
            "0.16 deg (~18 km) regional and 0.25 deg global ocean grids cannot resolve Provincetown Harbor breakwater shelter, Long Point wave refraction, or individual property exposure.",
            "Land cells and shallow masked coastal cells are strictly null (never zero-filled).",
            "Never add significant wave height directly to astronomical tide or PVHM3 storm surge.",
        ],
        notes="Uses atlocn.0p16 for Harbor, Cape Cod Bay, New England, and Northeast views and global.0p25 for basin-scale North Atlantic view.",
    )
    return manifest, subsets, urls
