"""NOAA GFS 0.25-degree operational wind (and MSLP helper) ingestor."""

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
from .wind_builder import build_wind_run_bundle

GFS_S3_BASE = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
DEFAULT_STEPS = list(range(0, 49, 3))


def _gfs_urls(run_dt: datetime, step_h: int) -> tuple[str, str]:
    ymd = run_dt.strftime("%Y%m%d")
    cyc = run_dt.strftime("%H")
    grib = f"{GFS_S3_BASE}/gfs.{ymd}/{cyc}/atmos/gfs.t{cyc}z.pgrb2.0p25.f{step_h:03d}"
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
        _, idx_last = _gfs_urls(candidate, steps[-1])
        _, idx_first = _gfs_urls(candidate, steps[0])
        if head_ok(idx_last, rate_limit_key="noaa_gfs") and head_ok(idx_first, rate_limit_key="noaa_gfs"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete NOAA GFS 0.25deg run found within lookback window")


def fetch_wind_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    # GFS 0.25deg run typically finishes ~4h after cycle init; expires 10h after cycle (6h cycle + 4h pub delay)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=4, minutes=15))
    expires_dt = chosen_run + timedelta(hours=13)

    wanted = {"UGRD:10 m above ground", "VGRD:10 m above ground", "GUST:surface"}
    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        grib_url, idx_url = _gfs_urls(chosen_run, h)
        idx_entries = parse_noaa_idx(fetch_text(idx_url, rate_limit_key="noaa_gfs"))
        msgs = fetch_noaa_idx_messages(grib_url, idx_entries, wanted, rate_limit_key="noaa_gfs")
        if "UGRD:10 m above ground" not in msgs or "VGRD:10 m above ground" not in msgs:
            raise ProviderFetchError(f"Missing 10m wind components in GFS step f{h:03d}")
        u_dec = decode_grib2_message(msgs["UGRD:10 m above ground"])
        v_dec = decode_grib2_message(msgs["VGRD:10 m above ground"])
        g_dec = decode_grib2_message(msgs["GUST:surface"]) if "GUST:surface" in msgs else None

        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if u_dec["meta"]["dataDate"] != expected_date or u_dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed GFS run date/time in f{h:03d}: {u_dec['meta']}")

        lons, lats = u_dec["lons"], u_dec["lats"]
        u_grid, v_grid = u_dec["grid"], v_dec["grid"]
        g_grid = g_dec["grid"] if g_dec is not None else None
        decoded_steps[h] = {"url": grib_url, "meta": u_dec["meta"]}

        def make_sampler(lo=lons, la=lats, ug=u_grid, vg=v_grid, gg=g_grid):
            def sampler(tlons: np.ndarray, tlats: np.ndarray) -> dict[str, Any]:
                u_s = sample_regular_ll(lo, la, ug, tlons, tlats, mode="bilinear")
                v_s = sample_regular_ll(lo, la, vg, tlons, tlats, mode="bilinear")
                g_s = sample_regular_ll(lo, la, gg, tlons, tlats, mode="bilinear") if gg is not None else None
                in_dom = np.isfinite(u_s) & np.isfinite(v_s)
                return {"u10": u_s, "v10": v_s, "gust": g_s, "in_domain": in_dom}
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [gfs] decoded step +{h}h", flush=True)

    manifest, subsets = build_wind_run_bundle(
        dataset="forecast.wind.gfs",
        model="NOAA GFS 0.25deg",
        model_id="gfs",
        provider="NOAA National Centers for Environmental Prediction (NCEP)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        step_samplers=step_samplers,
        domain_bbox_wgs84=(-180.0, -90.0, 180.0, 90.0),
        native_crs="EPSG:4326",
        resolution="0.25 deg global regular lat-lon (~25 km)",
        horizon_hours=48,
        cycle_hours=6,
        catalog_record_id="forecast.wind.gfs",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{GFS_S3_BASE}/gfs.{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}/atmos/"],
        recipe="forecast.providers.noaa_gfs",
        license_str="U.S. Government public domain (17 U.S.C. 105)",
        attribution="NOAA NCEP Global Forecast System (GFS 0.25 deg)",
        redistribution="permitted",
        limitations=[
            "0.25 deg (~25 km) global grid cannot resolve local Provincetown Harbor wind sheltering or pier microclimate.",
            "3-hourly forecast steps published here over 0..48h (upstream GFS runs 1-hourly to 120h); 15-minute cursor steps interpolate vector components.",
        ],
        notes="Fetched via byte-range .idx extraction from NOAA Open Data Dissemination (AWS S3).",
    )
    return manifest, subsets, decoded_steps
