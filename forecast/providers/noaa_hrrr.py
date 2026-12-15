"""NOAA HRRR 3 km CONUS operational wind ingestor with LCC grid-to-Earth vector rotation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGION_ORDER, build_region_grid
from .common import (
    ProviderFetchError,
    build_spherical_kdtree,
    decode_grib2_message,
    fetch_noaa_idx_messages,
    fetch_text,
    head_ok,
    parse_noaa_idx,
    query_kdtree,
    rotate_lcc_wind_to_earth,
)
from .wind_builder import build_wind_run_bundle

HRRR_S3_BASE = "https://noaa-hrrr-bdp-pds.s3.amazonaws.com"
DEFAULT_SYNOPTIC_STEPS = list(range(0, 49, 3))
HRRR_MAX_CHORD_DIST = 0.0012  # ~7.6 km max chord from 3 km HRRR grid center


def _hrrr_urls(run_dt: datetime, step_h: int) -> tuple[str, str]:
    ymd = run_dt.strftime("%Y%m%d")
    cyc = run_dt.strftime("%H")
    grib = f"{HRRR_S3_BASE}/hrrr.{ymd}/conus/hrrr.t{cyc}z.wrfsfcf{step_h:02d}.grib2"
    return grib, f"{grib}.idx"


def _precompute_target_points() -> tuple[np.ndarray, np.ndarray, dict[tuple[int, float, float], int]]:
    coords: list[tuple[float, float]] = []
    lookup: dict[tuple[int, float, float], int] = {}
    for st in CANONICAL_STATIONS.values():
        coords.append((float(st["lon"]), float(st["lat"])))
    for region_id in REGION_ORDER:
        lons, lats = build_region_grid(region_id)
        for lat in lats:
            for lon in lons:
                coords.append((float(lon), float(lat)))
    uniq = sorted(set(coords))
    tlons = np.array([c[0] for c in uniq], dtype=np.float64)
    tlats = np.array([c[1] for c in uniq], dtype=np.float64)
    for i, c in enumerate(uniq):
        lookup[(0, round(c[0], 4), round(c[1], 4))] = i
    return tlons, tlats, lookup


def find_latest_complete_synoptic_run(
    *,
    now: datetime | None = None,
    steps_hours: list[int] | None = None,
    lookback_cycles: int = 6,
) -> datetime:
    steps = steps_hours or DEFAULT_SYNOPTIC_STEPS
    cur = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    aligned_hour = (cur.hour // 6) * 6
    candidate = cur.replace(hour=aligned_hour, minute=0, second=0, microsecond=0)
    for _ in range(lookback_cycles):
        _, idx_last = _hrrr_urls(candidate, steps[-1])
        _, idx_first = _hrrr_urls(candidate, steps[0])
        if head_ok(idx_last, rate_limit_key="noaa_hrrr") and head_ok(idx_first, rate_limit_key="noaa_hrrr"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete 48h NOAA HRRR synoptic run found within lookback window")


def fetch_wind_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_SYNOPTIC_STEPS
    chosen_run = run_dt or find_latest_complete_synoptic_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=2, minutes=15))
    expires_dt = chosen_run + timedelta(hours=10)

    wanted = {"UGRD:10 m above ground", "VGRD:10 m above ground", "GUST:surface"}
    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    tlons, tlats, lookup = _precompute_target_points()
    idx_map = None
    in_dom_mask = None
    pt_lons = None
    domain_bbox = (-134.1, 21.14, -60.92, 52.62)
    lov_deg = -97.5
    latin1_deg = 38.5
    latin2_deg = 38.5

    for h in steps:
        grib_url, idx_url = _hrrr_urls(chosen_run, h)
        idx_entries = parse_noaa_idx(fetch_text(idx_url, rate_limit_key="noaa_hrrr"))
        msgs = fetch_noaa_idx_messages(grib_url, idx_entries, wanted, rate_limit_key="noaa_hrrr")
        if "UGRD:10 m above ground" not in msgs or "VGRD:10 m above ground" not in msgs:
            raise ProviderFetchError(f"Missing 10m wind components in HRRR step f{h:02d}")

        u_dec = decode_grib2_message(msgs["UGRD:10 m above ground"])
        v_dec = decode_grib2_message(msgs["VGRD:10 m above ground"])
        g_dec = decode_grib2_message(msgs["GUST:surface"]) if "GUST:surface" in msgs else None

        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if u_dec["meta"]["dataDate"] != expected_date or u_dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed HRRR run date/time in f{h:02d}: {u_dec['meta']}")

        if idx_map is None:
            grid_lons = u_dec["lons"]
            grid_lats = u_dec["lats"]
            domain_bbox = (
                round(float(grid_lons.min()), 2),
                round(float(grid_lats.min()), 2),
                round(float(grid_lons.max()), 2),
                round(float(grid_lats.max()), 2),
            )
            tree = build_spherical_kdtree(grid_lons, grid_lats)
            idx_map, in_dom_mask = query_kdtree(tree, tlons, tlats, max_chord_dist=HRRR_MAX_CHORD_DIST)
            pt_lons = grid_lons[idx_map]
            lov_deg = u_dec["meta"].get("LoVInDegrees", 262.5)
            latin1_deg = u_dec["meta"].get("Latin1InDegrees", 38.5)
            latin2_deg = u_dec["meta"].get("Latin2InDegrees", 38.5)

        u_sub = u_dec["values"][idx_map]
        v_sub = v_dec["values"][idx_map]
        g_sub = g_dec["values"][idx_map] if g_dec is not None else None
        uv_rel = int(u_dec["meta"].get("uvRelativeToGrid", 1))
        if uv_rel == 1:
            u_earth, v_earth = rotate_lcc_wind_to_earth(
                u_sub,
                v_sub,
                pt_lons,
                lov_deg=lov_deg,
                latin1_deg=latin1_deg,
                latin2_deg=latin2_deg,
            )
        else:
            u_earth, v_earth = u_sub, v_sub

        u_earth = np.where(in_dom_mask, u_earth, np.nan)
        v_earth = np.where(in_dom_mask, v_earth, np.nan)
        if g_sub is not None:
            g_sub = np.where(in_dom_mask, g_sub, np.nan)

        decoded_steps[h] = {"url": grib_url, "meta": u_dec["meta"]}

        def make_sampler(ue=u_earth, ve=v_earth, ge=g_sub, dom=in_dom_mask, lkp=lookup):
            def sampler(qlons: np.ndarray, qlats: np.ndarray) -> dict[str, Any]:
                indices = np.array([lkp[(0, round(float(lo), 4), round(float(la), 4))] for lo, la in zip(qlons, qlats)])
                return {
                    "u10": ue[indices],
                    "v10": ve[indices],
                    "gust": ge[indices] if ge is not None else None,
                    "in_domain": dom[indices],
                }
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [hrrr] decoded step +{h}h", flush=True)

    manifest, subsets = build_wind_run_bundle(
        dataset="forecast.wind.hrrr",
        model="NOAA HRRR 3km CONUS",
        model_id="hrrr",
        provider="NOAA National Centers for Environmental Prediction (NCEP)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        step_samplers=step_samplers,
        domain_bbox_wgs84=domain_bbox,
        native_crs="Lambert Conformal Conic (3 km CONUS)",
        resolution="3 km CONUS native LCC grid (nearest-grid subsetted to view points)",
        horizon_hours=48,
        cycle_hours=6,
        catalog_record_id="forecast.wind.hrrr",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{HRRR_S3_BASE}/hrrr.{chosen_run.strftime('%Y%m%d')}/conus/"],
        recipe="forecast.providers.noaa_hrrr",
        license_str="U.S. Government public domain (17 U.S.C. 105)",
        attribution="NOAA NCEP High-Resolution Rapid Refresh (HRRR 3 km CONUS)",
        redistribution="permitted",
        limitations=[
            "CONUS domain only (approx. -134.1 to -60.9 deg lon, 21.1 to 52.6 deg lat); eastern North Atlantic points return explicit null/outside_coverage gaps.",
            "Grid-relative LCC wind components rotated to true East/North using cone constant sin(38.5 deg) and central meridian -97.5 deg.",
            "Uses 48h synoptic HRRR cycles (00/06/12/18Z) sampled at 3-hour steps for 48-hour comparison alongside GFS/ECMWF/ICON; non-synoptic cycles run 18h.",
        ],
        domain_gap_note="Outside NOAA HRRR 3 km CONUS Lambert Conformal Conic domain (~east of 60.9W / north of 52.6N); no silent substitution performed.",
        notes="Grid-relative LCC wind rotated to Earth-relative true north; out-of-domain points masked null.",
    )
    return manifest, subsets, decoded_steps
