"""DWD ICON Global (~13 km icosahedral) operational wind ingestor via DWD Open Data."""

from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGION_ORDER, build_region_grid
from .common import (
    ProviderFetchError,
    build_spherical_kdtree,
    decode_grib2_message,
    fetch_bytes,
    head_ok,
    query_kdtree,
)
from .wind_builder import build_wind_run_bundle

DWD_ICON_BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon/p"
DEFAULT_STEPS = list(range(0, 49, 3))
ICON_MAX_CHORD_DIST = 0.005  # ~32 km generous match on ~13 km global icosahedral mesh


def _dwd_url(var: str, run_dt: datetime, step_h: int) -> str:
    run_tag = urllib.parse.quote(run_dt.strftime("%Y-%m-%dT%H:%M"), safe="")
    step_tag = f"PT{step_h:03d}H00M"
    return f"{DWD_ICON_BASE}/{var}/r/{run_tag}/s/{step_tag}.grib2"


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
        u_last = _dwd_url("U_10M", candidate, steps[-1])
        v_last = _dwd_url("V_10M", candidate, steps[-1])
        clat = _dwd_url("CLAT", candidate, 0)
        if head_ok(u_last, rate_limit_key="dwd") and head_ok(v_last, rate_limit_key="dwd") and head_ok(clat, rate_limit_key="dwd"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete DWD ICON Global run found within lookback window")


def fetch_wind_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=4, minutes=30))
    expires_dt = chosen_run + timedelta(hours=13)

    clat_dec = decode_grib2_message(fetch_bytes(_dwd_url("CLAT", chosen_run, 0), rate_limit_key="dwd"))
    clon_dec = decode_grib2_message(fetch_bytes(_dwd_url("CLON", chosen_run, 0), rate_limit_key="dwd"))
    grid_lats = clat_dec["values"]
    grid_lons = ((clon_dec["values"] + 180.0) % 360.0) - 180.0

    tlons, tlats, lookup = _precompute_target_points()
    tree = build_spherical_kdtree(grid_lons, grid_lats)
    idx_map, in_dom_mask = query_kdtree(tree, tlons, tlats, max_chord_dist=ICON_MAX_CHORD_DIST)
    del grid_lats, grid_lons, clat_dec, clon_dec, tree

    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        u_url = _dwd_url("U_10M", chosen_run, h)
        v_url = _dwd_url("V_10M", chosen_run, h)
        u_dec = decode_grib2_message(fetch_bytes(u_url, rate_limit_key="dwd"))
        v_dec = decode_grib2_message(fetch_bytes(v_url, rate_limit_key="dwd"))
        g_dec = None
        if h > 0:
            g_url = _dwd_url("VMAX_10M", chosen_run, h)
            try:
                g_dec = decode_grib2_message(fetch_bytes(g_url, rate_limit_key="dwd", retries=2))
            except ProviderFetchError:
                g_dec = None

        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if u_dec["meta"]["dataDate"] != expected_date or u_dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed DWD ICON run date/time in step {h}h: {u_dec['meta']}")

        u_sub = np.where(in_dom_mask, u_dec["values"][idx_map], np.nan)
        v_sub = np.where(in_dom_mask, v_dec["values"][idx_map], np.nan)
        g_sub = np.where(in_dom_mask, g_dec["values"][idx_map], np.nan) if g_dec is not None else None
        decoded_steps[h] = {"url": u_url, "meta": u_dec["meta"]}

        def make_sampler(ue=u_sub, ve=v_sub, ge=g_sub, dom=in_dom_mask, lkp=lookup):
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
        print(f"  [dwd-icon] decoded step +{h}h", flush=True)

    manifest, subsets = build_wind_run_bundle(
        dataset="forecast.wind.dwd-icon",
        model="DWD ICON Global (~13 km)",
        model_id="dwd-icon",
        provider="Deutscher Wetterdienst (DWD Open Data)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        step_samplers=step_samplers,
        domain_bbox_wgs84=(-180.0, -90.0, 180.0, 90.0),
        native_crs="ICON icosahedral unstructured mesh (R3B7, ~13 km)",
        resolution="~13 km global icosahedral mesh (CLAT/CLON nearest cell)",
        horizon_hours=48,
        cycle_hours=6,
        catalog_record_id="forecast.wind.dwd-icon",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{DWD_ICON_BASE}/U_10M/r/"],
        recipe="forecast.providers.dwd_icon",
        license_str="CC BY 4.0 / GeoNutzV (DWD Open Data)",
        attribution="Deutscher Wetterdienst (DWD) ICON Global (CC BY 4.0)",
        redistribution="permitted-with-attribution",
        limitations=[
            "Native icosahedral R3B7 (~13 km) mesh sampled to target grid points via spherical KD-tree using official CLAT/CLON coordinates.",
            "Maximum 10 m wind gust (VMAX_10M) is omitted at initialization step 0h and reported as null.",
        ],
        notes="Uses DWD Open Data v1 unstructured ICON GRIB2 files with official CLAT/CLON icosahedral cell coordinates.",
    )
    return manifest, subsets, decoded_steps
