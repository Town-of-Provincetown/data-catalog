"""DWD GWAM 0.25-degree Open Data operational total-sea, wind-wave, and swell ingestor."""

from __future__ import annotations

import bz2
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGION_ORDER, build_region_grid
from .common import (
    ProviderFetchError,
    decode_grib2_message,
    fetch_bytes,
    fetch_text,
    sample_regular_ll,
)
from .wave_builder import build_wave_run_bundle

DWD_GWAM_BASE = "https://opendata.dwd.de/weather/maritime/wave_models/gwam/grib"
DEFAULT_STEPS = list(range(0, 49, 3))
GWAM_VARS = {
    "swh": ("swh", "SWH"),
    "per": ("tm10", "TM10"),
    "dir": ("mwd", "MWD"),
    "ww_h": ("shww", "SHWW"),
    "ww_p": ("mpww", "MPWW"),
    "ww_d": ("mdww", "MDWW"),
    "sw_h": ("shts", "SHTS"),
    "sw_p": ("mpts", "MPTS"),
    "sw_d": ("mdts", "MDTS"),
}


def _gwam_url(run_dt: datetime, dir_var: str, file_var: str, step_h: int) -> str:
    cyc = run_dt.strftime("%H")
    ymdh = run_dt.strftime("%Y%m%d%H")
    return f"{DWD_GWAM_BASE}/{cyc}/{dir_var}/GWAM_{file_var}_{ymdh}_{step_h:03d}.grib2.bz2"


def _precompute_targets() -> tuple[np.ndarray, np.ndarray, dict[tuple[float, float], int]]:
    coords: list[tuple[float, float]] = []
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
    lookup = {(round(c[0], 4), round(c[1], 4)): i for i, c in enumerate(uniq)}
    return tlons, tlats, lookup


def find_latest_complete_run(*, steps_hours: list[int] | None = None) -> datetime:
    steps = steps_hours or DEFAULT_STEPS
    max_step = f"{steps[-1]:03d}"
    candidates: list[datetime] = []
    for cyc in ("12", "00"):
        listing = fetch_text(f"{DWD_GWAM_BASE}/{cyc}/swh/", rate_limit_key="dwd")
        found = re.findall(r"GWAM_SWH_(\d{10})_(\d{3})\.grib2\.bz2", listing)
        by_run: dict[str, set[str]] = {}
        for ymdh, st in found:
            by_run.setdefault(ymdh, set()).add(st)
        for ymdh, st_set in by_run.items():
            if "000" in st_set and max_step in st_set:
                candidates.append(datetime.strptime(ymdh, "%Y%m%d%H").replace(tzinfo=timezone.utc))
    if not candidates:
        raise ProviderFetchError("No complete DWD GWAM 0.25deg run found")
    return max(candidates)


def _fetch_and_sample_step(
    chosen_run: datetime,
    step_h: int,
    tlons: np.ndarray,
    tlats: np.ndarray,
) -> tuple[int, dict[str, Any], str]:
    def grab(item: tuple[str, tuple[str, str]]) -> tuple[str, dict[str, Any], str]:
        key, (dir_var, file_var) = item
        url = _gwam_url(chosen_run, dir_var, file_var, step_h)
        raw_bz2 = fetch_bytes(
            url,
            timeout=20,
            retries=5,
            backoff_seconds=(0.8, 1.5, 3.0, 6.0),
            rate_limit_key="dwd_gwam",
            min_interval_seconds=0.05,
        )
        return key, decode_grib2_message(bz2.decompress(raw_bz2)), url

    with ThreadPoolExecutor(max_workers=4) as pool:
        decoded_list = list(pool.map(grab, GWAM_VARS.items()))

    decoded_vars = {k: dec for k, dec, _ in decoded_list}
    swh_url = next(u for k, _, u in decoded_list if k == "swh")

    base = decoded_vars["swh"]
    expected_date = int(chosen_run.strftime("%Y%m%d"))
    expected_time = int(chosen_run.strftime("%H%M"))
    if base["meta"]["dataDate"] != expected_date or base["meta"]["dataTime"] != expected_time:
        raise ProviderFetchError(f"Mixed DWD GWAM run date/time in step {step_h}h")

    lons, lats = base["lons"], base["lats"]
    lat_min, lat_max = float(lats[0]), float(lats[-1])
    in_dom = (tlats >= lat_min) & (tlats <= lat_max)
    sampled: dict[str, Any] = {"in_domain": in_dom}
    for k, dec in decoded_vars.items():
        arr = sample_regular_ll(lons, lats, dec["grid"], tlons, tlats, mode="nearest")
        sampled[k] = np.where(in_dom, arr, np.nan)
    print(f"  [dwd-gwam] decoded step +{step_h}h", flush=True)
    return step_h, sampled, swh_url


def fetch_wave_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, str]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=5))
    expires_dt = chosen_run + timedelta(hours=18)

    tlons, tlats, lookup = _precompute_targets()
    samplers: dict[int, Any] = {}
    urls: dict[int, str] = {}

    for step_h in steps:
        h, sampled, swh_url = _fetch_and_sample_step(chosen_run, step_h, tlons, tlats)
        urls[h] = swh_url

        def make_sampler(sm=sampled, lkp=lookup):
            def sampler(qlons: np.ndarray, qlats: np.ndarray) -> dict[str, Any]:
                indices = np.array([lkp[(round(float(lo), 4), round(float(la), 4))] for lo, la in zip(qlons, qlats)])
                return {k: v[indices] for k, v in sm.items()}
            return sampler

        samplers[h] = make_sampler()

    region_step_samplers = {reg: samplers for reg in ("harbor", "cape-cod-bay", "new-england", "northeast", "north-atlantic")}
    manifest, subsets = build_wave_run_bundle(
        dataset="forecast.waves.dwd-gwam",
        model="DWD GWAM 0.25deg",
        model_id="dwd-gwam",
        provider="Deutscher Wetterdienst (DWD Open Data)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        region_step_samplers=region_step_samplers,
        domain_bbox_wgs84=(-180.0, -85.25, 180.0, 89.25),
        native_crs="EPSG:4326",
        resolution="0.25 deg global ocean regular lat-lon (~28 km, 85.25S-89.25N)",
        horizon_hours=48,
        cycle_hours=12,
        period_measure="mean_wave_period_m10 (TM10 total sea); wind wave mean period (MPWW); swell mean period (MPTS)",
        partitions_available={"total_sea": True, "wind_waves": True, "swell": True},
        catalog_record_id="forecast.waves.dwd-gwam",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{DWD_GWAM_BASE}/{chosen_run.strftime('%H')}/"],
        recipe="forecast.providers.dwd_gwam",
        license_str="CC BY 4.0 / GeoNutzV (DWD Open Data)",
        attribution="Deutscher Wetterdienst (DWD) GWAM Global Wave Model (CC BY 4.0)",
        redistribution="permitted-with-attribution",
        limitations=[
            "12-hourly run cycle (00Z and 12Z) published ~4-5h after initialization; coarser temporal cadence than 6-hourly GFS-Wave/WAM.",
            "0.25 deg (~28 km) global grid cannot resolve Cape Cod Bay shallow shoaling, Provincetown Harbor breakwater shelter, or individual property exposure.",
            "Land cells are strictly masked null; never add significant wave height to astronomical tide or PVHM3 storm surge.",
        ],
        notes="Decoded from DWD Open Data bzip2-compressed GRIB2 files covering total sea, wind waves, and primary swell.",
    )
    return manifest, subsets, urls
