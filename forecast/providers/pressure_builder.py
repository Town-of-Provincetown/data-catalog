"""Shared assembly of V3 regional MSLP subsets and run manifests."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGIONS, REGION_ORDER, build_region_grid, compute_view_coverage
from ..timegrid import format_utc
from ..units import HPA_TO_INHG, classify_pressure_trend, compute_pressure_change_3h, hpa_to_inhg, pa_to_hpa


def _pressure_hpa_or_none(pa_val: float) -> float | None:
    if pa_val is None or not math.isfinite(pa_val):
        return None
    return pa_to_hpa(float(pa_val))


def build_pressure_run_bundle(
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
    grib_parameter: str,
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
    """Assemble validated MSLP manifest and all 5 regional subsets from step samplers."""
    run_iso = format_utc(run_dt)
    issued_iso = format_utc(issued_dt)
    retrieved_iso = format_utc(retrieved_dt)
    expires_iso = format_utc(expires_dt)
    run_id = run_dt.strftime("%Y%m%dT%H%MZ")
    valid_times = [format_utc(run_dt + timedelta(hours=h)) for h in steps_hours]

    units_map = {
        "mslp_hpa": "hPa",
        "mslp_inhg": "inHg",
        "delta_3h_hpa": "hPa/3h",
        "delta_3h_inhg": "inHg/3h",
    }
    conventions = {
        "pressure_type": "mean_sea_level_pressure",
        "distinct_from_surface_pressure": True,
        "grib_parameter": grib_parameter,
        "inhg_conversion_factor": HPA_TO_INHG,
        "inhg_formula": "1 inHg = 33.86388640341 hPa (mslp_inhg = mslp_hpa * 0.029529983071445)",
        "steady_band_hpa": 0.5,
        "three_hour_change_rule": "Same-run (t - t-3h) only; unavailable with reason='missing_history' at +0h or 'incompatible_run' across runs.",
        "water_level_preservation": "NOAA PVHM3 tide/surge and CO-OPS 8446121 remain unchanged in MLLW (1983-2001) without barometric adjustment.",
    }

    station_keys = list(CANONICAL_STATIONS.keys())
    station_lons = np.array([CANONICAL_STATIONS[k]["lon"] for k in station_keys], dtype=np.float64)
    station_lats = np.array([CANONICAL_STATIONS[k]["lat"] for k in station_keys], dtype=np.float64)

    station_in_domain: dict[str, bool] = {k: False for k in station_keys}
    station_points_by_time: dict[str, dict[str, dict[str, Any]]] = {k: {} for k in station_keys}
    for idx_t, h in enumerate(steps_hours):
        st_res = step_samplers[h](station_lons, station_lats)
        pa_arr, mask_arr = st_res["mslp_pa"], st_res["in_domain"]
        vt = valid_times[idx_t]
        for i, key in enumerate(station_keys):
            in_dom = bool(mask_arr[i])
            if in_dom:
                station_in_domain[key] = True
            mslp_hpa = _pressure_hpa_or_none(float(pa_arr[i])) if in_dom else None
            station_points_by_time[key][vt] = {
                "mslp_hpa": mslp_hpa,
                "run_time": run_iso,
            }

    station_step_data: dict[str, list[dict[str, Any]]] = {k: [] for k in station_keys}
    for key in station_keys:
        if not station_in_domain[key]:
            continue
        pts = station_points_by_time[key]
        for vt in valid_times:
            mslp_hpa = pts[vt]["mslp_hpa"]
            mslp_inhg = hpa_to_inhg(mslp_hpa)
            chg = compute_pressure_change_3h(pts, vt, expected_run_time=run_iso)
            station_step_data[key].append(
                {
                    "mslp_hpa": mslp_hpa,
                    "mslp_inhg": mslp_inhg,
                    "delta_3h_hpa": chg["delta_3h_hpa"],
                    "delta_3h_inhg": chg["delta_3h_inhg"],
                    "trend": chg["trend"],
                    "change_reason": chg["reason"],
                }
            )

    subsets: dict[str, dict[str, Any]] = {}
    coverage_summary: dict[str, Any] = {}

    for region_id in REGION_ORDER:
        lons, lats = build_region_grid(region_id)
        mesh_lon, mesh_lat = np.meshgrid(np.asarray(lons, dtype=np.float64), np.asarray(lats, dtype=np.float64))
        flat_lons = mesh_lon.ravel()
        flat_lats = mesh_lat.ravel()

        hpa_series: list[list[float | None]] = []
        inhg_series: list[list[float | None]] = []
        dhpa_series: list[list[float | None]] = []
        dinhg_series: list[list[float | None]] = []
        trend_series: list[list[str]] = []

        domain_mask_first: list[bool] | None = None
        value_mask_first: list[bool] | None = None
        hpa_by_hour: dict[int, list[float | None]] = {}

        for h in steps_hours:
            sampled = step_samplers[h](flat_lons, flat_lats)
            pa_arr, mask_arr = sampled["mslp_pa"], sampled["in_domain"]
            if domain_mask_first is None:
                domain_mask_first = [bool(x) for x in mask_arr]
                value_mask_first = [
                    bool(m and math.isfinite(float(p)))
                    for m, p in zip(mask_arr, pa_arr)
                ]

            row_hpa: list[float | None] = []
            row_inhg: list[float | None] = []
            for i in range(len(flat_lons)):
                if not mask_arr[i]:
                    row_hpa.append(None)
                    row_inhg.append(None)
                else:
                    hpa_val = _pressure_hpa_or_none(float(pa_arr[i]))
                    row_hpa.append(hpa_val)
                    row_inhg.append(hpa_to_inhg(hpa_val))
            hpa_by_hour[h] = row_hpa

            prev_row = hpa_by_hour.get(h - 3)
            row_dhpa: list[float | None] = []
            row_dinhg: list[float | None] = []
            row_trend: list[str] = []
            for i in range(len(flat_lons)):
                cur_hpa = row_hpa[i]
                prev_hpa = prev_row[i] if prev_row is not None else None
                if cur_hpa is None or prev_hpa is None:
                    row_dhpa.append(None)
                    row_dinhg.append(None)
                    row_trend.append("unavailable")
                else:
                    delta_hpa = round(cur_hpa - prev_hpa, 2)
                    delta_inhg = round(delta_hpa * HPA_TO_INHG, 3)
                    row_dhpa.append(delta_hpa)
                    row_dinhg.append(delta_inhg)
                    row_trend.append(classify_pressure_trend(delta_hpa))

            hpa_series.append(row_hpa)
            inhg_series.append(row_inhg)
            dhpa_series.append(row_dhpa)
            dinhg_series.append(row_dinhg)
            trend_series.append(row_trend)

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
            "layer": "pressure",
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
            "units": units_map,
            "conventions": conventions,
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
            "fields": ["mslp_hpa", "mslp_inhg", "delta_3h_hpa", "delta_3h_inhg", "trend"],
            "data": {
                "mslp_hpa": hpa_series,
                "mslp_inhg": inhg_series,
                "delta_3h_hpa": dhpa_series,
                "delta_3h_inhg": dinhg_series,
                "trend": trend_series,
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
        "layer": "pressure",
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
        "units": units_map,
        "conventions": conventions,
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
