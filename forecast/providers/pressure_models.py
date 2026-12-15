"""MSLP ingestors reusing approved atmospheric runs from wind work (GFS, HRRR, ECMWF IFS, DWD ICON)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ..timegrid import parse_utc
from . import dwd_icon, ecmwf_ifs, noaa_gfs, noaa_hrrr
from .common import (
    ProviderFetchError,
    build_spherical_kdtree,
    decode_grib2_message,
    fetch_bytes,
    fetch_noaa_idx_messages,
    fetch_text,
    parse_noaa_idx,
    query_kdtree,
    sample_regular_ll,
)
from .pressure_builder import build_pressure_run_bundle

DEFAULT_STEPS = list(range(0, 49, 3))
DEFAULT_FORECASTS_ROOT = Path("browser/data/forecasts")


def resolve_wind_run_dt(forecasts_root: Path, model_id: str) -> datetime:
    """Resolve the exact approved run_time published for forecast.wind.<model_id>."""
    latest_path = forecasts_root / "latest" / f"forecast.wind.{model_id}.json"
    if not latest_path.is_file():
        raise ProviderFetchError(f"Missing wind latest pointer {latest_path} required to align pressure run")
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    manifest = json.loads((forecasts_root / latest["manifest_path"]).read_text(encoding="utf-8"))
    return parse_utc(manifest["run_time"])


def fetch_gfs_pressure_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
    forecasts_root: Path = DEFAULT_FORECASTS_ROOT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or resolve_wind_run_dt(forecasts_root, "gfs")
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=4, minutes=15))
    expires_dt = chosen_run + timedelta(hours=13)

    wanted = {"PRMSL:mean sea level"}
    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        grib_url, idx_url = noaa_gfs._gfs_urls(chosen_run, h)
        idx_entries = parse_noaa_idx(fetch_text(idx_url, rate_limit_key="noaa_gfs"))
        msgs = fetch_noaa_idx_messages(grib_url, idx_entries, wanted, rate_limit_key="noaa_gfs")
        if "PRMSL:mean sea level" not in msgs:
            raise ProviderFetchError(f"Missing PRMSL:mean sea level in GFS step f{h:03d}")
        dec = decode_grib2_message(msgs["PRMSL:mean sea level"])
        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if dec["meta"]["dataDate"] != expected_date or dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed GFS run date/time in f{h:03d}: {dec['meta']}")

        lons, lats, grid = dec["lons"], dec["lats"], dec["grid"]
        decoded_steps[h] = {"url": grib_url, "meta": dec["meta"]}

        def make_sampler(lo=lons, la=lats, gr=grid):
            def sampler(tlons: np.ndarray, tlats: np.ndarray) -> dict[str, Any]:
                vals = sample_regular_ll(lo, la, gr, tlons, tlats, mode="bilinear")
                return {"mslp_pa": vals, "in_domain": np.isfinite(vals)}
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [gfs pressure] decoded step +{h}h", flush=True)

    manifest, subsets = build_pressure_run_bundle(
        dataset="forecast.pressure.gfs",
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
        grib_parameter="PRMSL:mean sea level (Pa)",
        catalog_record_id="forecast.pressure.gfs",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{noaa_gfs.GFS_S3_BASE}/gfs.{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}/atmos/"],
        recipe="forecast.providers.pressure_models.fetch_gfs_pressure_run",
        license_str="U.S. Government public domain (17 U.S.C. 105)",
        attribution="NOAA NCEP Global Forecast System (GFS 0.25 deg)",
        redistribution="permitted",
        limitations=[
            "Synoptic 0.25-degree global grid resolves regional pressure gradients rather than microscale coastal gusts.",
            "Three-hour change is unavailable at +0h (missing_history) and across mismatched runs (incompatible_run).",
            "Do not apply barometric pressure adjustments on top of NOAA PVHM3 storm surge forecasts.",
        ],
        notes="Decoded PRMSL:mean sea level via NOAA S3 .idx byte ranges aligned to forecast.wind.gfs run.",
    )
    return manifest, subsets, decoded_steps


def fetch_hrrr_pressure_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
    forecasts_root: Path = DEFAULT_FORECASTS_ROOT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or resolve_wind_run_dt(forecasts_root, "hrrr")
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=2, minutes=15))
    expires_dt = chosen_run + timedelta(hours=10)

    wanted = {"MSLMA:mean sea level"}
    tlons, tlats, lookup = noaa_hrrr._precompute_target_points()
    idx_map = None
    in_dom_mask = None
    domain_bbox = (-134.1, 21.14, -60.92, 52.62)

    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        grib_url, idx_url = noaa_hrrr._hrrr_urls(chosen_run, h)
        idx_entries = parse_noaa_idx(fetch_text(idx_url, rate_limit_key="noaa_hrrr"))
        msgs = fetch_noaa_idx_messages(grib_url, idx_entries, wanted, rate_limit_key="noaa_hrrr")
        if "MSLMA:mean sea level" not in msgs:
            raise ProviderFetchError(f"Missing MSLMA:mean sea level in HRRR step f{h:02d}")
        dec = decode_grib2_message(msgs["MSLMA:mean sea level"])
        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if dec["meta"]["dataDate"] != expected_date or dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed HRRR run date/time in f{h:02d}: {dec['meta']}")

        if idx_map is None:
            grid_lons = dec["lons"]
            grid_lats = dec["lats"]
            domain_bbox = (
                round(float(grid_lons.min()), 2),
                round(float(grid_lats.min()), 2),
                round(float(grid_lons.max()), 2),
                round(float(grid_lats.max()), 2),
            )
            tree = build_spherical_kdtree(grid_lons, grid_lats)
            idx_map, in_dom_mask = query_kdtree(tree, tlons, tlats, max_chord_dist=noaa_hrrr.HRRR_MAX_CHORD_DIST)
            del tree

        p_sub = np.where(in_dom_mask, dec["values"][idx_map], np.nan)
        decoded_steps[h] = {"url": grib_url, "meta": dec["meta"]}

        def make_sampler(parr=p_sub, marr=in_dom_mask, lkp=lookup):
            def sampler(qlons: np.ndarray, qlats: np.ndarray) -> dict[str, Any]:
                indices = np.array([lkp[(0, round(float(lo), 4), round(float(la), 4))] for lo, la in zip(qlons, qlats)])
                return {"mslp_pa": parr[indices], "in_domain": marr[indices]}
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [hrrr pressure] decoded step +{h}h", flush=True)

    manifest, subsets = build_pressure_run_bundle(
        dataset="forecast.pressure.hrrr",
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
        native_crs="LambertConformal (3 km CONUS)",
        resolution="3 km CONUS Lambert Conformal (~0.03 deg regional subset)",
        horizon_hours=48,
        cycle_hours=6,
        grib_parameter="MSLMA:mean sea level (Pa, distinct from PRES:surface)",
        catalog_record_id="forecast.pressure.hrrr",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{noaa_hrrr.HRRR_S3_BASE}/hrrr.{chosen_run.strftime('%Y%m%d')}/conus/"],
        recipe="forecast.providers.pressure_models.fetch_hrrr_pressure_run",
        license_str="U.S. Government public domain (17 U.S.C. 105)",
        attribution="NOAA NCEP High-Resolution Rapid Refresh (HRRR 3 km CONUS)",
        redistribution="permitted",
        domain_gap_note="CONUS Lambert Conformal domain only; central and eastern North Atlantic lie outside HRRR coverage and are never filled from GFS.",
        limitations=[
            "CONUS domain ends in the western North Atlantic; North Atlantic storm tracks beyond CONUS return explicit outside_coverage gaps.",
            "48-hour horizon requires synoptic 00/06/12/18Z cycles; 10-hour operational expiry from run_time.",
            "Do not apply barometric pressure adjustments on top of NOAA PVHM3 storm surge forecasts.",
        ],
        notes="Decoded MSLMA:mean sea level (distinct from PRES:surface) aligned to forecast.wind.hrrr run.",
    )
    return manifest, subsets, decoded_steps


def fetch_ecmwf_ifs_pressure_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
    forecasts_root: Path = DEFAULT_FORECASTS_ROOT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or resolve_wind_run_dt(forecasts_root, "ecmwf-ifs")
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=6))
    expires_dt = chosen_run + timedelta(hours=14)

    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        grib_url, idx_url = ecmwf_ifs._ecmwf_urls(ecmwf_ifs.ECMWF_PRIMARY_BASE, chosen_run, h)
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
            s3_grib, s3_idx = ecmwf_ifs._ecmwf_urls(ecmwf_ifs.ECMWF_S3_BASE, chosen_run, h)
            grib_url = s3_grib
            idx_text = fetch_text(
                s3_idx,
                timeout=15,
                retries=3,
                backoff_seconds=(1.0, 2.5, 5.0),
                rate_limit_key="ecmwf_s3",
                min_interval_seconds=0.6,
            )
        entries = [json.loads(line) for line in idx_text.splitlines() if line.strip()]
        msl_info = next((item for item in entries if item.get("param") == "msl" and item.get("levtype") == "sfc"), None)
        if msl_info is None:
            msl_info = next((item for item in entries if item.get("param") == "msl"), None)
        if msl_info is None:
            raise ProviderFetchError(f"Missing param=msl in ECMWF IFS step +{h}h")

        dec = decode_grib2_message(ecmwf_ifs._fetch_ecmwf_step_range(chosen_run, h, msl_info))
        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if dec["meta"]["dataDate"] != expected_date or dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed ECMWF IFS run date/time in +{h}h: {dec['meta']}")

        lons, lats, grid = dec["lons"], dec["lats"], dec["grid"]
        decoded_steps[h] = {"url": grib_url, "meta": dec["meta"]}

        def make_sampler(lo=lons, la=lats, gr=grid):
            def sampler(tlons: np.ndarray, tlats: np.ndarray) -> dict[str, Any]:
                vals = sample_regular_ll(lo, la, gr, tlons, tlats, mode="bilinear")
                return {"mslp_pa": vals, "in_domain": np.isfinite(vals)}
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [ecmwf-ifs pressure] decoded step +{h}h", flush=True)

    manifest, subsets = build_pressure_run_bundle(
        dataset="forecast.pressure.ecmwf-ifs",
        model="ECMWF IFS 0.25deg Open Data",
        model_id="ecmwf-ifs",
        provider="European Centre for Medium-Range Weather Forecasts (ECMWF)",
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
        grib_parameter="msl (ECMWF Open Data paramId 151, Pa, distinct from sp surface pressure)",
        catalog_record_id="forecast.pressure.ecmwf-ifs",
        catalog_edition="2026-12-15.1",
        upstream_urls=[
            f"{ecmwf_ifs.ECMWF_PRIMARY_BASE}/{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}z/ifs/0p25/oper/",
            f"{ecmwf_ifs.ECMWF_S3_BASE}/{chosen_run.strftime('%Y%m%d')}/{chosen_run.strftime('%H')}z/ifs/0p25/oper/",
        ],
        recipe="forecast.providers.pressure_models.fetch_ecmwf_ifs_pressure_run",
        license_str="CC BY 4.0 (ECMWF Open Data)",
        attribution="ECMWF Integrated Forecasting System (IFS) 0.25 deg Open Data (CC BY 4.0)",
        redistribution="permitted-with-attribution",
        limitations=[
            "ECMWF Open Data provides 0.25-degree synoptic downsampled grids with ~5-6h publication delay.",
            "Three-hour change is unavailable at +0h (missing_history) and across mismatched runs (incompatible_run).",
            "Do not apply barometric pressure adjustments on top of NOAA PVHM3 storm surge forecasts.",
        ],
        notes="Decoded param=msl via ECMWF Open Data primary/S3 byte ranges aligned to forecast.wind.ecmwf-ifs.",
    )
    return manifest, subsets, decoded_steps


def fetch_dwd_icon_pressure_run(
    *,
    run_dt: datetime | None = None,
    steps_hours: list[int] | None = None,
    forecasts_root: Path = DEFAULT_FORECASTS_ROOT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[int, dict[str, Any]]]:
    steps = steps_hours or DEFAULT_STEPS
    chosen_run = run_dt or resolve_wind_run_dt(forecasts_root, "dwd-icon")
    retrieved_dt = datetime.now(timezone.utc).replace(microsecond=0)
    issued_dt = min(retrieved_dt, chosen_run + timedelta(hours=4, minutes=30))
    expires_dt = chosen_run + timedelta(hours=13)

    clat_dec = decode_grib2_message(
        fetch_bytes(dwd_icon._dwd_url("CLAT", chosen_run, 0), timeout=20, retries=5, rate_limit_key="dwd")
    )
    clon_dec = decode_grib2_message(
        fetch_bytes(dwd_icon._dwd_url("CLON", chosen_run, 0), timeout=20, retries=5, rate_limit_key="dwd")
    )
    grid_lats = clat_dec["values"]
    grid_lons = ((clon_dec["values"] + 180.0) % 360.0) - 180.0

    tlons, tlats, lookup = dwd_icon._precompute_target_points()
    tree = build_spherical_kdtree(grid_lons, grid_lats)
    idx_map, in_dom_mask = query_kdtree(tree, tlons, tlats, max_chord_dist=dwd_icon.ICON_MAX_CHORD_DIST)
    del grid_lats, grid_lons, clat_dec, clon_dec, tree

    step_samplers: dict[int, Any] = {}
    decoded_steps: dict[int, dict[str, Any]] = {}

    for h in steps:
        p_url = dwd_icon._dwd_url("PMSL", chosen_run, h)
        p_dec = decode_grib2_message(
            fetch_bytes(p_url, timeout=20, retries=5, backoff_seconds=(0.8, 1.5, 3.0, 6.0), rate_limit_key="dwd")
        )
        expected_date = int(chosen_run.strftime("%Y%m%d"))
        expected_time = int(chosen_run.strftime("%H%M"))
        if p_dec["meta"]["dataDate"] != expected_date or p_dec["meta"]["dataTime"] != expected_time:
            raise ProviderFetchError(f"Mixed DWD ICON run date/time in +{h}h: {p_dec['meta']}")

        p_sub = np.where(in_dom_mask, p_dec["values"][idx_map], np.nan)
        decoded_steps[h] = {"url": p_url, "meta": p_dec["meta"]}
        del p_dec

        def make_sampler(parr=p_sub, marr=in_dom_mask, lkp=lookup):
            def sampler(qlons: np.ndarray, qlats: np.ndarray) -> dict[str, Any]:
                indices = np.array([lkp[(0, round(float(lo), 4), round(float(la), 4))] for lo, la in zip(qlons, qlats)])
                return {"mslp_pa": parr[indices], "in_domain": marr[indices]}
            return sampler

        step_samplers[h] = make_sampler()
        print(f"  [dwd-icon pressure] decoded step +{h}h", flush=True)

    manifest, subsets = build_pressure_run_bundle(
        dataset="forecast.pressure.dwd-icon",
        model="DWD ICON Global (~13km)",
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
        native_crs="DWD ICON R3B7 unstructured icosahedral (~13 km)",
        resolution="0.125 deg equivalent global unstructured icosahedral (~13 km)",
        horizon_hours=48,
        cycle_hours=6,
        grib_parameter="PMSL (DWD ICON mean sea level pressure, Pa, distinct from PS surface pressure)",
        catalog_record_id="forecast.pressure.dwd-icon",
        catalog_edition="2026-12-15.1",
        upstream_urls=[f"{dwd_icon.DWD_ICON_BASE}/PMSL/"],
        recipe="forecast.providers.pressure_models.fetch_dwd_icon_pressure_run",
        license_str="CC BY 4.0 / GeoNutzV (DWD Open Data)",
        attribution="Deutscher Wetterdienst (DWD) ICON Global Model (CC BY 4.0)",
        redistribution="permitted-with-attribution",
        limitations=[
            "Unstructured icosahedral (~13 km) values sampled onto EPSG:4326 regional subsets.",
            "Three-hour change is unavailable at +0h (missing_history) and across mismatched runs (incompatible_run).",
            "Do not apply barometric pressure adjustments on top of NOAA PVHM3 storm surge forecasts.",
        ],
        notes="Decoded PMSL across DWD ICON R3B7 icosahedral mesh aligned to forecast.wind.dwd-icon run.",
    )
    return manifest, subsets, decoded_steps
