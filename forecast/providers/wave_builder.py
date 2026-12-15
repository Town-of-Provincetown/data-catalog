"""Shared assembly of V3 regional wave and swell subsets and manifests."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from ..regions import CANONICAL_STATIONS, REGIONS, REGION_ORDER, build_region_grid, compute_view_coverage
from ..timegrid import format_utc
from ..units import M_TO_FT


def _opt_round(val: Any, digits: int = 2) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _opt_ft(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f * M_TO_FT, 2)


def _opt_bearing(val: Any) -> tuple[float | None, float | None]:
    if val is None:
        return None, None
    f = float(val)
    if not math.isfinite(f):
        return None, None
    d_from = round(f % 360.0, 1)
    if abs(d_from - 360.0) < 0.05:
        d_from = 0.0
    d_toward = round((d_from + 180.0) % 360.0, 1)
    if abs(d_toward - 360.0) < 0.05:
        d_toward = 0.0
    return d_from, d_toward


def build_wave_run_bundle(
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
    region_step_samplers: dict[str, dict[int, Any]],
    domain_bbox_wgs84: tuple[float, float, float, float],
    native_crs: str,
    resolution: str,
    horizon_hours: int,
    cycle_hours: int,
    period_measure: str,
    partitions_available: dict[str, bool],
    catalog_record_id: str,
    catalog_edition: str,
    upstream_urls: list[str],
    recipe: str,
    license_str: str,
    attribution: str,
    redistribution: str,
    limitations: list[str],
    notes: str = "",
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Assemble validated wave/swell manifest and all 5 regional subsets with explicit land masking."""
    run_iso = format_utc(run_dt)
    issued_iso = format_utc(issued_dt)
    retrieved_iso = format_utc(retrieved_dt)
    expires_iso = format_utc(expires_dt)
    run_id = run_dt.strftime("%Y%m%dT%H%MZ")
    valid_times = [format_utc(run_dt + timedelta(hours=h)) for h in steps_hours]

    subsets: dict[str, dict[str, Any]] = {}
    coverage_summary: dict[str, Any] = {}

    fields = [
        "wave_height_m",
        "wave_height_ft",
        "wave_period_s",
        "wave_from_deg",
        "wave_toward_deg",
        "wind_wave_height_ft",
        "wind_wave_period_s",
        "wind_wave_from_deg",
        "swell_height_ft",
        "swell_period_s",
        "swell_from_deg",
    ]
    units = {
        "wave_height_m": "m",
        "wave_height_ft": "ft",
        "wave_period_s": "s",
        "wave_from_deg": "deg_true",
        "wave_toward_deg": "deg_true",
        "wind_wave_height_ft": "ft",
        "wind_wave_period_s": "s",
        "wind_wave_from_deg": "deg_true",
        "swell_height_ft": "ft",
        "swell_period_s": "s",
        "swell_from_deg": "deg_true",
    }
    conventions = {
        "period_measure": period_measure,
        "bearing_convention": "meteorological_from_true_north",
        "travel_direction_convention": "(wave_from_deg + 180) % 360 (direction wave crests travel toward)",
        "partitions_available": partitions_available,
        "land_mask": "Land and missing ocean cells are strictly null (never zero-filled).",
        "tide_surge_separation": "Never add significant wave height directly to astronomical tide or PVHM3 storm surge.",
        "coastal_shelter_limitation": "Regional 0.16-0.25 deg wave grids cannot resolve Provincetown Harbor breakwater shelter, Long Point shoaling, or individual waterfront property exposure.",
    }

    station_keys = list(CANONICAL_STATIONS.keys())
    station_lons = np.array([CANONICAL_STATIONS[k]["lon"] for k in station_keys], dtype=np.float64)
    station_lats = np.array([CANONICAL_STATIONS[k]["lat"] for k in station_keys], dtype=np.float64)

    for region_id in REGION_ORDER:
        samplers = region_step_samplers[region_id]
        lons, lats = build_region_grid(region_id)
        mesh_lon, mesh_lat = np.meshgrid(np.asarray(lons, dtype=np.float64), np.asarray(lats, dtype=np.float64))
        flat_lons = mesh_lon.ravel()
        flat_lats = mesh_lat.ravel()

        data_series: dict[str, list[list[float | None]]] = {f: [] for f in fields}
        domain_mask_first: list[bool] | None = None
        value_mask_first: list[bool] | None = None

        for h in steps_hours:
            s = samplers[h](flat_lons, flat_lats)
            in_dom = s["in_domain"]
            swh = s["swh"]
            per = s["per"]
            wdir = s["dir"]
            ww_h = s.get("ww_h")
            ww_p = s.get("ww_p")
            ww_d = s.get("ww_d")
            sw_h = s.get("sw_h")
            sw_p = s.get("sw_p")
            sw_d = s.get("sw_d")

            if domain_mask_first is None:
                domain_mask_first = [bool(x) for x in in_dom]
                value_mask_first = [bool(d and math.isfinite(float(v))) for d, v in zip(in_dom, swh)]

            rows: dict[str, list[float | None]] = {f: [] for f in fields}
            for i in range(len(flat_lons)):
                if not in_dom[i] or not math.isfinite(float(swh[i])):
                    for f in fields:
                        rows[f].append(None)
                else:
                    d_from, d_toward = _opt_bearing(wdir[i] if wdir is not None else None)
                    ww_from, _ = _opt_bearing(ww_d[i] if ww_d is not None else None)
                    sw_from, _ = _opt_bearing(sw_d[i] if sw_d is not None else None)
                    rows["wave_height_m"].append(_opt_round(swh[i], 2))
                    rows["wave_height_ft"].append(_opt_ft(swh[i]))
                    rows["wave_period_s"].append(_opt_round(per[i] if per is not None else None, 2))
                    rows["wave_from_deg"].append(d_from)
                    rows["wave_toward_deg"].append(d_toward)
                    rows["wind_wave_height_ft"].append(_opt_ft(ww_h[i] if ww_h is not None else None))
                    rows["wind_wave_period_s"].append(_opt_round(ww_p[i] if ww_p is not None else None, 2))
                    rows["wind_wave_from_deg"].append(ww_from)
                    rows["swell_height_ft"].append(_opt_ft(sw_h[i] if sw_h is not None else None))
                    rows["swell_period_s"].append(_opt_round(sw_p[i] if sw_p is not None else None, 2))
                    rows["swell_from_deg"].append(sw_from)
            for f in fields:
                data_series[f].append(rows[f])

        cov = compute_view_coverage(
            region_id,
            lons,
            lats,
            domain_mask=domain_mask_first,
            value_mask=value_mask_first,
            land_mask_note="Land and unresolved coastal cells are masked as null; regional grids cannot resolve Provincetown breakwater shelter or property exposure.",
        )
        coverage_summary[region_id] = {
            "status": cov["status"],
            "covered_bbox_wgs84": cov["covered_bbox_wgs84"],
            "point_count": cov["point_count"],
            "valid_point_count": cov["valid_point_count"],
            "masked_or_gap_points": cov["masked_or_gap_points"],
            "gaps": cov["gaps"],
        }

        station_step_rows: dict[str, list[dict[str, Any] | None]] = {k: [] for k in station_keys}
        station_in_dom: dict[str, bool] = {k: False for k in station_keys}
        station_has_ocean: dict[str, bool] = {k: False for k in station_keys}
        for h in steps_hours:
            st_s = samplers[h](station_lons, station_lats)
            for idx, key in enumerate(station_keys):
                if bool(st_s["in_domain"][idx]):
                    station_in_dom[key] = True
                h_m = float(st_s["swh"][idx])
                if not st_s["in_domain"][idx] or not math.isfinite(h_m):
                    station_step_rows[key].append(None)
                    continue
                station_has_ocean[key] = True
                d_from, d_toward = _opt_bearing(st_s["dir"][idx] if st_s.get("dir") is not None else None)
                ww_from, ww_toward = _opt_bearing(st_s["ww_d"][idx] if st_s.get("ww_d") is not None else None)
                sw_from, sw_toward = _opt_bearing(st_s["sw_d"][idx] if st_s.get("sw_d") is not None else None)
                station_step_rows[key].append(
                    {
                        "wave_height_m": _opt_round(h_m, 2),
                        "wave_height_ft": _opt_ft(h_m),
                        "wave_period_s": _opt_round(st_s["per"][idx] if st_s.get("per") is not None else None, 2),
                        "wave_from_deg": d_from,
                        "wave_toward_deg": d_toward,
                        "wind_waves": (
                            {
                                "height_ft": _opt_ft(st_s["ww_h"][idx]),
                                "period_s": _opt_round(st_s["ww_p"][idx] if st_s.get("ww_p") is not None else None, 2),
                                "from_deg": ww_from,
                                "toward_deg": ww_toward,
                            }
                            if st_s.get("ww_h") is not None and math.isfinite(float(st_s["ww_h"][idx]))
                            else None
                        ),
                        "swell": (
                            {
                                "height_ft": _opt_ft(st_s["sw_h"][idx]),
                                "period_s": _opt_round(st_s["sw_p"][idx] if st_s.get("sw_p") is not None else None, 2),
                                "from_deg": sw_from,
                                "toward_deg": sw_toward,
                            }
                            if st_s.get("sw_h") is not None and math.isfinite(float(st_s["sw_h"][idx]))
                            else None
                        ),
                    }
                )

        reg_bbox = REGIONS[region_id].bbox_wgs84
        stations_out: dict[str, Any] = {}
        for key in station_keys:
            st = CANONICAL_STATIONS[key]
            in_reg = reg_bbox[0] <= st["lon"] <= reg_bbox[2] and reg_bbox[1] <= st["lat"] <= reg_bbox[3]
            if not in_reg and key not in ("macmillan_pier", "cape_cod_bay", "offshore_gulf_of_maine", "inland_cape_cod"):
                continue
            if not station_in_dom[key]:
                st_status = "outside_coverage"
                st_reason = "Outside wave model domain"
                in_cov = False
                series = []
            elif not station_has_ocean[key]:
                st_status = "masked_land"
                st_reason = "Masked as land or unresolved coastal cell in regional wave grid"
                in_cov = False
                series = []
            else:
                st_status = "available"
                st_reason = None
                in_cov = True
                series = station_step_rows[key]

            stations_out[key] = {
                "name": st["name"],
                "lon": st["lon"],
                "lat": st["lat"],
                "in_coverage": in_cov,
                "status": st_status,
                "reason": st_reason,
                "series": series,
            }

        subsets[region_id] = {
            "schema_version": 1,
            "dataset": dataset,
            "run_id": run_id,
            "layer": "waves",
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
            "units": units,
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
            "fields": fields,
            "data": data_series,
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
        "layer": "waves",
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
        "units": units,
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
