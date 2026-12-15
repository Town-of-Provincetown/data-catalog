"""Shared assembly of V3 regional wind subsets and run manifests."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGIONS, REGION_ORDER, build_region_grid, compute_view_coverage
from ..timegrid import format_utc
from ..units import MS_TO_KT, uv_to_wind


def _round_or_none(val: float, digits: int = 2) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return round(float(val), digits)


def build_wind_run_bundle(
    *,
    dataset: str,
    model: str,
    model_id: str,
    provider: str,
    run_dt: datetime,
    issued_dt: datetime,
    retrieved_dt: datetime,
    expires_dt: datetime,
    steps_hours: list[int],
    native_step_seconds: int,
    step_samplers: dict[int, Any],
    domain_bbox_wgs84: tuple[float, float, float, float],
    native_crs: str,
    resolution: str,
    horizon_hours: int,
    cycle_hours: int,
    catalog_record_id: str,
    catalog_edition: str,
    upstream_urls: list[str],
    recipe: str,
    license_str: str,
    attribution: str,
    redistribution: str,
    limitations: list[str],
    domain_gap_note: str | None = None,
    notes: str = "",
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Assemble validated wind manifest and all 5 regional subset payloads from step samplers."""
    run_iso = format_utc(run_dt)
    issued_iso = format_utc(issued_dt)
    retrieved_iso = format_utc(retrieved_dt)
    expires_iso = format_utc(expires_dt)
    run_id = run_dt.strftime("%Y%m%dT%H%MZ")
    valid_times = [format_utc(run_dt + timedelta(hours=h)) for h in steps_hours]

    subsets: dict[str, dict[str, Any]] = {}
    coverage_summary: dict[str, Any] = {}

    station_keys = list(CANONICAL_STATIONS.keys())
    station_lons = np.array([CANONICAL_STATIONS[k]["lon"] for k in station_keys], dtype=np.float64)
    station_lats = np.array([CANONICAL_STATIONS[k]["lat"] for k in station_keys], dtype=np.float64)

    # Sample stations once across all steps
    station_step_data: dict[str, list[dict[str, Any] | None]] = {k: [] for k in station_keys}
    station_in_domain: dict[str, bool] = {k: False for k in station_keys}
    for h in steps_hours:
        st_res = step_samplers[h](station_lons, station_lats)
        u_arr, v_arr, g_arr, mask_arr = st_res["u10"], st_res["v10"], st_res["gust"], st_res["in_domain"]
        for i, key in enumerate(station_keys):
            in_dom = bool(mask_arr[i])
            if in_dom:
                station_in_domain[key] = True
            u_val = float(u_arr[i])
            v_val = float(v_arr[i])
            if not in_dom or not math.isfinite(u_val) or not math.isfinite(v_val):
                station_step_data[key].append(None)
                continue
            w = uv_to_wind(u_val, v_val)
            g_val = float(g_arr[i]) if g_arr is not None and math.isfinite(float(g_arr[i])) else None
            w["wind_gust_kt"] = round(g_val * MS_TO_KT, 2) if g_val is not None else None
            station_step_data[key].append(w)

    for region_id in REGION_ORDER:
        lons, lats = build_region_grid(region_id)
        mesh_lon, mesh_lat = np.meshgrid(np.asarray(lons, dtype=np.float64), np.asarray(lats, dtype=np.float64))
        flat_lons = mesh_lon.ravel()
        flat_lats = mesh_lat.ravel()

        u_series: list[list[float | None]] = []
        v_series: list[list[float | None]] = []
        spd_series: list[list[float | None]] = []
        gust_series: list[list[float | None]] = []
        from_series: list[list[float | None]] = []
        toward_series: list[list[float | None]] = []

        domain_mask_first: list[bool] | None = None
        value_mask_first: list[bool] | None = None

        for h in steps_hours:
            sampled = step_samplers[h](flat_lons, flat_lats)
            u_arr, v_arr, g_arr, mask_arr = sampled["u10"], sampled["v10"], sampled["gust"], sampled["in_domain"]
            if domain_mask_first is None:
                domain_mask_first = [bool(x) for x in mask_arr]
                value_mask_first = [
                    bool(m and math.isfinite(float(u)) and math.isfinite(float(v)))
                    for m, u, v in zip(mask_arr, u_arr, v_arr)
                ]

            row_u: list[float | None] = []
            row_v: list[float | None] = []
            row_spd: list[float | None] = []
            row_gust: list[float | None] = []
            row_from: list[float | None] = []
            row_toward: list[float | None] = []
            for i in range(len(flat_lons)):
                if not mask_arr[i] or not math.isfinite(float(u_arr[i])) or not math.isfinite(float(v_arr[i])):
                    row_u.append(None)
                    row_v.append(None)
                    row_spd.append(None)
                    row_gust.append(None)
                    row_from.append(None)
                    row_toward.append(None)
                else:
                    w = uv_to_wind(float(u_arr[i]), float(v_arr[i]))
                    row_u.append(w["u10_ms"])
                    row_v.append(w["v10_ms"])
                    row_spd.append(w["wind_speed_kt"])
                    row_from.append(w["wind_from_deg"])
                    row_toward.append(w["wind_toward_deg"])
                    g_val = float(g_arr[i]) if g_arr is not None and math.isfinite(float(g_arr[i])) else None
                    row_gust.append(round(g_val * MS_TO_KT, 2) if g_val is not None else None)
            u_series.append(row_u)
            v_series.append(row_v)
            spd_series.append(row_spd)
            gust_series.append(row_gust)
            from_series.append(row_from)
            toward_series.append(row_toward)

        cov = compute_view_coverage(
            region_id,
            lons,
            lats,
            domain_mask=domain_mask_first,
            value_mask=value_mask_first,
            domain_gap_note=domain_gap_note,
        )
        coverage_summary[region_id] = {
            "status": cov["status"],
            "covered_bbox_wgs84": cov["covered_bbox_wgs84"],
            "point_count": cov["point_count"],
            "valid_point_count": cov["valid_point_count"],
            "masked_or_gap_points": cov["masked_or_gap_points"],
            "gaps": cov["gaps"],
        }

        reg_bbox = REGIONS[region_id].bbox_wgs84
        stations_out: dict[str, Any] = {}
        for key in station_keys:
            st = CANONICAL_STATIONS[key]
            in_reg = (
                reg_bbox[0] <= st["lon"] <= reg_bbox[2]
                and reg_bbox[1] <= st["lat"] <= reg_bbox[3]
            )
            if not in_reg and key != "macmillan_pier":
                continue
            in_dom = station_in_domain[key]
            stations_out[key] = {
                "name": st["name"],
                "lon": st["lon"],
                "lat": st["lat"],
                "in_coverage": in_dom,
                "status": "available" if in_dom else "outside_coverage",
                "reason": None if in_dom else (domain_gap_note or "Outside model geographic domain"),
                "series": station_step_data[key] if in_dom else [],
            }

        subsets[region_id] = {
            "schema_version": 1,
            "dataset": dataset,
            "run_id": run_id,
            "layer": "wind",
            "region": region_id,
            "model": model,
            "model_id": model_id,
            "provider": provider,
            "data_kind": "forecast",
            "synthetic": False,
            "run_time": run_iso,
            "issued_at": issued_iso,
            "retrieved_at": retrieved_iso,
            "expires_at": expires_iso,
            "native_step_seconds": native_step_seconds,
            "valid_times": valid_times,
            "units": {
                "u10_ms": "m/s",
                "v10_ms": "m/s",
                "wind_speed_kt": "kn",
                "wind_gust_kt": "kn",
                "wind_from_deg": "deg_true",
                "wind_toward_deg": "deg_true",
            },
            "conventions": {
                "direction_convention": "meteorological_from_deg_true",
                "particle_travel_convention": "(wind_from_deg + 180) % 360",
                "calm_threshold_ms": 0.05,
                "gust_separation": "Surface wind gusts reported independently from sustained 10 m vectors and KPVC station observations; null where provider omits gusts (e.g. step 0h).",
            },
            "coverage": cov,
            "grid": {
                "crs": "EPSG:4326",
                "native_crs": native_crs,
                "resolution": resolution,
                "longitudes": lons,
                "latitudes": lats,
                "shape": [len(lats), len(lons)],
            },
            "missing_value": None,
            "fields": ["u10_ms", "v10_ms", "wind_speed_kt", "wind_gust_kt", "wind_from_deg", "wind_toward_deg"],
            "data": {
                "u10_ms": u_series,
                "v10_ms": v_series,
                "wind_speed_kt": spd_series,
                "wind_gust_kt": gust_series,
                "wind_from_deg": from_series,
                "wind_toward_deg": toward_series,
            },
            "stations": stations_out,
            "provenance": {
                "catalog_record_id": catalog_record_id,
                "catalog_edition": catalog_edition,
                "upstream_urls": upstream_urls,
                "source_cycle": run_dt.strftime("%HZ"),
                "recipe": recipe,
            },
            "attribution": attribution,
            "license": license_str,
            "limitations": limitations,
        }

    manifest = {
        "schema_version": 1,
        "dataset": dataset,
        "run_id": run_id,
        "layer": "wind",
        "model": model,
        "model_id": model_id,
        "provider": provider,
        "data_kind": "forecast",
        "synthetic": False,
        "run_time": run_iso,
        "issued_at": issued_iso,
        "retrieved_at": retrieved_iso,
        "expires_at": expires_iso,
        "valid_from": valid_times[0],
        "valid_to": valid_times[-1],
        "valid_times": valid_times,
        "native_step_seconds": native_step_seconds,
        "units": {
            "u10_ms": "m/s",
            "v10_ms": "m/s",
            "wind_speed_kt": "kn",
            "wind_gust_kt": "kn",
            "wind_from_deg": "deg_true",
            "wind_toward_deg": "deg_true",
        },
        "conventions": {
            "direction_convention": "meteorological_from_deg_true",
            "particle_travel_convention": "(wind_from_deg + 180) % 360",
            "calm_threshold_ms": 0.05,
        },
        "grid": {
            "crs": "EPSG:4326",
            "native_crs": native_crs,
            "resolution": resolution,
            "axes": ["longitude", "latitude"],
            "domain_bbox_wgs84": list(domain_bbox_wgs84),
            "horizon_hours": horizon_hours,
            "cycle_hours": cycle_hours,
        },
        "coverage": coverage_summary,
        "provenance": {
            "catalog_record_id": catalog_record_id,
            "catalog_edition": catalog_edition,
            "upstream_urls": upstream_urls,
            "source_cycle": run_dt.strftime("%HZ"),
            "recipe": recipe,
            "notes": notes,
        },
        "license": license_str,
        "attribution": attribution,
        "redistribution": redistribution,
        "limitations": limitations,
        "missing_value": None,
        "completeness": {
            "expected_steps": list(steps_hours),
            "present_steps": list(steps_hours),
            "missing_steps": [],
            "complete": True,
            "mixed_runs": False,
            "run_times_found": [run_iso],
        },
        "subsets": {},
    }
    return manifest, subsets
