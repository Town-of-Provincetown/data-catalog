"""ECMWF WAM 0.25-degree Open Data operational total-sea wave ingestor."""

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
from .wave_builder import build_wave_run_bundle

ECMWF_PRIMARY_BASE = "https://data.ecmwf.int/forecasts"
ECMWF_S3_BASE = "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com"
DEFAULT_STEPS = list(range(0, 49, 3))


def _wam_urls(base: str, run_dt: datetime, step_h: int) -> tuple[str, str]:
    ymd = run_dt.strftime("%Y%m%d")
    cyc = run_dt.strftime("%H")
    stamp = f"{ymd}{cyc}0000"
    grib = f"{base}/{ymd}/{cyc}z/ifs/0p25/wave/{stamp}-{step_h}h-wave-fc.grib2"
    idx = f"{base}/{ymd}/{cyc}z/ifs/0p25/wave/{stamp}-{step_h}h-wave-fc.index"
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
        _, idx_last = _wam_urls(ECMWF_PRIMARY_BASE, candidate, steps[-1])
        _, idx_first = _wam_urls(ECMWF_PRIMARY_BASE, candidate, steps[0])
        if head_ok(idx_last, rate_limit_key="ecmwf") and head_ok(idx_first, rate_limit_key="ecmwf"):
            return candidate
        candidate -= timedelta(hours=6)
    raise ProviderFetchError("No complete ECMWF WAM 0.25deg Open Data run found within lookback window")


def _fetch_wam_range(chosen_run: datetime, step_h: int, info: dict[str, Any]) -> bytes:
    byte_range = f"bytes={info['_offset']}-{info['_offset'] + info['_length'] - 1}"
    primary_grib, _ = _wam_urls(ECMWF_PRIMARY_BASE, chosen_run, step_h)
    s3_grib, _ = _wam_urls(ECMWF_S3_BASE, chosen_run, step_h)
    last_err: Exception | None = None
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
    raise last_err or ProviderFetchError(f"Failed ECMWF WAM range fetch step {step_h}h")


def fetch_wave_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, str]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or find_latest_complete_run(steps_hours=steps)
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=6, minutes=30))
    expires_dt = chosen_run + timedelta(hours=14)

    samplers: dict[int, Any] = {}
    urls: dict[int, str] = {}

    for h in steps:
        grib_url, idx_url = _wam_urls(ECMWF_PRIMARY_BASE, chosen_run, h)
        try:
            idx_text = fetch_text(idx_url, timeout=15, retries=3, backoff_seconds=(1.0, 2.5, 5.0), rate_limit_key="ecmwf", min_interval_seconds=0.45)
        except ProviderFetchError:
            grib_url, idx_url = _wam_urls(ECMWF_S3_BASE, chosen_run, h)
            idx_text = fetch_text(idx_url, timeout=15, retries=4, backoff_seconds=(1.0, 2.5, 5.0, 8.0), rate_limit_key="ecmwf_s3", min_interval_seconds=0.6)

        items = [json.loads(line) for line in idx_text.splitlines() if line.strip()]
        pmap = {item["param"]: item for item in items if item.get("param") in ("swh", "mwp", "pp1d", "mwd")}
        if "swh" not in pmap:
            raise ProviderFetchError(f"Missing swh in ECMWF WAM step {h}h")

        dec = {p: decode_grib2_message(_fetch_wam_range(chosen_run, h, pmap[p])) for p in ("swh", "mwp", "mwd") if p in pmap}
        base = dec["swh"]
        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if base["meta"]["dataDate"] != expected_date or base["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed ECMWF WAM run date/time in step {h}h")

        lons, lats = base["lons"], base["lats"]
        swh_g = base["grid"]
        mwp_g = dec["mwp"]["grid"] if "mwp" in dec else None
        mwd_g = dec["mwd"]["grid"] if "mwd" in dec else None
        urls[h] = grib_url

        def make_sampler(lo=lons, la=lats, sg=swh_g, pg=mwp_g, dg=mwd_g):
            def sampler(tlons: np.ndarray, tlats: np.ndarray) -> dict[str, Any]:
                in_dom = np.ones(len(tlons), dtype=bool)
                return {
                    "in_domain": in_dom,
                    "swh": sample_regular_ll(lo, la, sg, tlons, tlats, mode="nearest"),
                    "per": sample_regular_ll(lo, la, pg, tlons, tlats, mode="nearest") if pg is not None else None,
                    "dir": sample_regular_ll(lo, la, dg, tlons, tlats, mode="nearest") if dg is not None else None,
                    "ww_h": None,
                    "ww_p": None,
                    "ww_d": None,
                    "sw_h": None,
                    "sw_p": None,
                    "sw_d": None,
                }
            return sampler

        samplers[h] = make_sampler()
        print(f"  [ecmwf-wam] decoded step +{h}h", flush=True)

    region_step_samplers = {reg: samplers for reg in ("harbor", "cape-cod-bay", "new-england", "northeast", "north-atlantic")}
    manifest, subsets = build_wave_run_bundle(
        dataset="forecast.waves.ecmwf-wam",
        model="ECMWF WAM 0.25deg",
        model_id="ecmwf-wam",
        provider="European Centre for Medium-Range Weather Forecasts (ECMWF Open Data)",
        run_dt=chosen_run,
        issued_dt=issued_dt,
        retrieved_dt=retrieved_dt,
        expires_dt=expires_dt,
        steps_hours=steps,
        native_step_seconds=10800,
        region_step_samplers=region_step_samplers,
        domain_bbox_wgs84=(-180.0, -90.0, 180.0, 90.0),
        native_crs="EPSG:4326",
        resolution="0.25 deg global regular lat-lon (~28 km)",
        horizon_hours=48,
        cycle_hours=6,
        period_measure="mean_wave_period (mwp, total sea); peak period pp1d also available upstream",
        partitions_available={"total_sea": True, "wind_waves": False, "swell": False},
        catalog_record_id="forecast.waves.ecmwf-wam",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{ECMWF_PRIMARY_BASE}/{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}z/ifs/0p25/wave/"],
        recipe="forecast.providers.ecmwf_wam",
        license_str="CC BY 4.0 (ECMWF Open Data)",
        attribution="Copyright ECMWF (CC BY 4.0 Open Data)",
        redistribution="permitted-with-attribution",
        limitations=[
            "ECMWF Open Data wave stream publishes total sea (swh, mwp, pp1d, mwd) only; wind-wave and swell partitions are explicitly null (unavailable in open-data stream, never silently substituted from another model).",
            "0.25 deg (~28 km) global grid cannot resolve Cape Cod Bay nearshore refraction, Provincetown Harbor breakwater shelter, or individual property exposure.",
            "Land cells are strictly masked null; never add significant wave height to tide or storm surge.",
        ],
        notes="Decoded from ECMWF Open Data wave GRIB2 byte ranges; longitudes unwrapped to sorted -180..180.",
    )
    return manifest, subsets, urls
