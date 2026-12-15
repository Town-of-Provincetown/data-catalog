"""ECMWF IFS 0.25-degree Open Data operational wind ingestor."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from .common import (
    ProviderFetchError,
    decode_grib2_message,
    fetch_bytes,
    fetch_text,
    head_ok,
    sample_regular_ll,
)
from .wind_builder import build_wind_run_bundle

ECMWF_PRIMARY_BASE = "https://data.ecmwf.int/forecasts"
ECMWF_S3_BASE = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
DEFAULT_STEPS = list(range(0, 49, 3))


def _ecmwf_urls(base: str, run_dt: datetime, step_h: int) -> tuple[str, str]:
    ymd = run_dt.strftime("%Y%m%d")
    cyc_hr = run_dt.strftime("%H")
    stamp = f"{ymd}{cyc_hr}0000"
    grib = f"{base}/{ymd}/{cyc_hr}z/ifs/0p25/oper/{stamp}-{step_h}h-oper-fc.grib2"
    idx = f"{base}/{ymd}/{cyc_hr}z/ifs/0p25/oper/{stamp}-{step_h}h-oper-fc.index"
    return grib, idx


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
        _, idx_last = _ecmwf_urls(ECMWF_PRIMARY_BASE, candidate, steps[-1])
        _, idx_first = _ecmwf_urls(ECMWF_PRIMARY_BASE, candidate, steps[0])
        if head_ok(idx_last, rate_limit_key="ecmwf") and head_ok(idx_first, rate_limit_key="ecmwf"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete ECMWF IFS 0.25deg Open Data run found within lookback window")


def _fetch_ecmwf_step_range(chosen_run: datetime, step_h: int, info: dict[str, Any]) -> bytes:
    byte_range = f"bytes={info['_offset']}-{info['_offset'] + info['_length'] - 1}"
    primary_grib, _ = _ecmwf_urls(ECMWF_PRIMARY_BASE, chosen_run, step_h)
    s3_grib, _ = _ecmwf_urls(ECMWF_S3_BASE, chosen_run, step_h)
    for url, key, wait_s in (
        (primary_grib, "ecmwf", 0.45),
        (s3_grib, "ecmwf_s3", 0.6),
        (primary_grib, "ecmwf", 1.5),
    ):
        try:
            return fetch_bytes(
                url,
                headers={"Range": byte_range},
                timeout=15,
                retries=3,
                backoff_seconds=(1.0, 2.5, 5.0),
                rate_limit_key=key,
                min_interval_seconds=wait_s,
            )
        except ProviderFetchError as exc:
            last_err = exc
    raise last_err


def fetch_wind_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=6))
    expires_dt = chosen_run + timedelta(hours=14)

    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        grib_url, idx_url = _ecmwf_urls(ECMWF_PRIMARY_BASE, chosen_run, h)
        try:
            idx_text = fetch_text(
                idx_url,
                timeout=15,
                retries=3,
                backoff_seconds=(1.0, 2.5, 5.0),
                rate_limit_key="ecmwf",
                min_interval_seconds=0.45,
            )
        except ProviderFetchError:
            grib_url, idx_url = _ecmwf_urls(ECMWF_S3_BASE, chosen_run, h)
            idx_text = fetch_text(
                idx_url,
                timeout=15,
                retries=4,
                backoff_seconds=(1.0, 2.5, 5.0, 8.0),
                rate_limit_key="ecmwf_s3",
                min_interval_seconds=0.6,
            )

        items = [json.loads(line) for line in idx_text.splitlines() if line.strip()]
        sfc_map = {
            item["param"]: item
            for item in items
            if item.get("levtype") == "sfc" and item.get("param") in ("10u", "10v", "10fg")
        }
        if "10u" not in sfc_map or "10v" not in sfc_map:
            raise ProviderFetchError(f"Missing 10u/10v in ECMWF IFS step {h}h")

        raw_msgs = {}
        for param in ("10u", "10v", "10fg"):
            if param not in sfc_map:
                continue
            info = sfc_map[param]
            if param == "10fg" and (h == 0 or int(info["_length"]) < 1000):
                continue
            raw_msgs[param] = _fetch_ecmwf_step_range(chosen_run, h, info)

        u_dec = decode_grib2_message(raw_msgs["10u"])
        v_dec = decode_grib2_message(raw_msgs["10v"])
        g_dec = decode_grib2_message(raw_msgs["10fg"]) if "10fg" in raw_msgs else None

        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if u_dec["meta"]["dataDate"] != expected_date or u_dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed ECMWF run date/time in step {h}h: {u_dec['meta']}")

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
        print(f"  [ecmwf-ifs] decoded step +{h}h", flush=True)

    manifest, subsets = build_wind_run_bundle(
        dataset="forecast.wind.ecmwf-ifs",
        model="ECMWF IFS 0.25deg",
        model_id="ecmwf-ifs",
        provider="European Centre for Medium-Range Weather Forecasts (ECMWF Open Data)",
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
        catalog_record_id="forecast.wind.ecmwf-ifs",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{ECMWF_PRIMARY_BASE}/{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}z/ifs/0p25/oper/"],
        recipe="forecast.providers.ecmwf_ifs",
        license_str="CC BY 4.0 (ECMWF Open Data)",
        attribution="Copyright ECMWF (CC BY 4.0 Open Data)",
        redistribution="permitted-with-attribution",
        limitations=[
            "0.25 deg (~25 km) Open Data global grid cannot resolve harbor-scale wind sheltering.",
            "10 m wind gust (10fg, max over previous 3 hours) is unavailable at initialization step 0h and reported as null.",
        ],
        notes="Decoded from ECMWF Open Data GRIB2 byte ranges; longitudes unwrapped from 180..-180 to sorted -180..180.",
    )
    return manifest, subsets, decoded_steps
