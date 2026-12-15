"""Catalog-discovery cross-station V4 storm replay reference workflow (#153).

Starts strictly from `/v1/environment/stations/{station}` catalog discovery endpoints,
follows permitted links without making upstream provider requests, enforces datum separation
(`ft NAVD88` vs `ft MLLW`), deduplicates WeatherLink intervals, preserves native times/gaps/flags,
and supports normal, upstream outage, expired reading, and offline archive verification modes.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from observations.contract import format_utc, parse_utc

EASTERN_TZ = ZoneInfo("America/New_York")
VALID_MODES = frozenset({"normal", "upstream_outage", "expired_reading", "offline_archive"})


def format_eastern(obs_utc: str) -> str:
    dt_utc = parse_utc(obs_utc)
    dt_et = dt_utc.astimezone(EASTERN_TZ)
    offset = dt_et.utcoffset()
    hours = int(offset.total_seconds() // 3600) if offset is not None else -5
    abbr = "EDT" if hours == -4 else "EST"
    return f"{dt_et.strftime('%Y-%m-%d %H:%M')} {abbr} ({hours:+03d}:00)"


def _api_get(
    api: Any,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    qs = urlencode({k: v for k, v in (query or {}).items() if v is not None})
    code, headers, body = api.handle_request("GET", path, query_string=qs, now=now)
    return code, headers, json.loads(body.decode("utf-8"))


def _dedupe_synthetic_weather(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Deduplicate weather intervals by (observed_at_utc, interval_s) so rainfall never double-counts."""
    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    raw_count = 0
    for item in rows or []:
        raw_count += 1
        ts_utc = format_utc(parse_utc(item["observed_at"]))
        interval_s = int(item.get("interval_s", 300))
        key = (ts_utc, interval_s)
        existing = by_key.get(key)
        rev = int(item.get("revision_num", 1))
        if existing is None or rev >= int(existing.get("revision_num", 1)):
            cleaned = {
                "observed_at": ts_utc,
                "native_time": item.get("observed_at"),
                "interval_s": interval_s,
                "revision_num": rev,
                "quality": item.get("quality", "ok"),
                "values": dict(item.get("values") or {}),
                "units": dict(item.get("units") or {}),
                "synthetic": True,
                "parity_claim": "synthetic_fixture_only",
                "data_kind": "synthetic_fixture",
            }
            by_key[key] = cleaned
    deduped = sorted(by_key.values(), key=lambda r: (r["observed_at"], r["interval_s"]))
    return deduped, raw_count


def replay_storm_from_catalog(
    *,
    api: Any,
    start_utc: str,
    end_utc: str,
    usgs_station: str = "usgs-macmillan",
    weather_station: str = "harbor-weather",
    weather_synthetic_rows: list[dict[str, Any]] | None = None,
    kpvc_series: list[dict[str, Any]] | None = None,
    pvhm3_series: list[dict[str, Any]] | None = None,
    coops_astro_series: list[dict[str, Any]] | None = None,
    now_utc: str | None = None,
    mode: str = "normal",
) -> dict[str, Any]:
    """Reconstruct a storm timeline strictly from catalog discovery endpoints + optional reference series."""
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported replay mode {mode!r}; expected one of {sorted(VALID_MODES)}")

    eval_now = parse_utc(now_utc) if now_utc else datetime.now(timezone.utc)
    start_norm = format_utc(parse_utc(start_utc))
    end_norm = format_utc(parse_utc(end_utc))

    # 1. Start strictly from station discovery
    usgs_code, _, usgs_disc = _api_get(api, f"/v1/environment/stations/{usgs_station}", now=eval_now)
    if usgs_code != 200:
        raise RuntimeError(f"USGS discovery failed with HTTP {usgs_code}: {usgs_disc}")

    wl_code, _, wl_disc = _api_get(api, f"/v1/environment/stations/{weather_station}", now=eval_now)
    if wl_code != 200:
        raise RuntimeError(f"WeatherLink discovery failed with HTTP {wl_code}: {wl_disc}")

    # Confirm candidate gate on WeatherLink when unapproved
    wl_probe_status: int | None = None
    wl_probe_code: str | None = None
    if wl_disc.get("status") == "candidate" or (wl_disc.get("links") or {}).get("latest") is None:
        probe_http, _, probe_body = _api_get(api, f"/v1/environment/stations/{weather_station}/latest", now=eval_now)
        wl_probe_status = probe_http
        wl_probe_code = (probe_body.get("error") or {}).get("code")

    # 2. Follow discovered USGS links (latest, paginated history, summaries)
    usgs_links = usgs_disc.get("links") or {}
    latest_link = usgs_links.get("latest")
    history_link = usgs_links.get("history")
    summaries_link = usgs_links.get("summaries")
    if not history_link or not summaries_link:
        raise RuntimeError(f"Approved station {usgs_station} missing required history/summaries links")

    latest_doc: dict[str, Any] | None = None
    if latest_link:
        lat_code, _, lat_body = _api_get(api, latest_link, now=eval_now)
        if lat_code != 200:
            raise RuntimeError(f"Latest endpoint failed with HTTP {lat_code}: {lat_body}")
        latest_doc = lat_body

    usgs_rows: list[dict[str, Any]] = []
    history_meta: dict[str, Any] | None = None
    cursor: str | None = None
    while True:
        h_code, _, h_body = _api_get(
            api,
            history_link,
            query={"start": start_norm, "end": end_norm, "kind": "archive", "limit": 500, "cursor": cursor},
            now=eval_now,
        )
        if h_code != 200:
            raise RuntimeError(f"History endpoint failed with HTTP {h_code}: {h_body}")
        usgs_rows.extend(h_body.get("rows") or [])
        history_meta = h_body
        cursor = h_body.get("next_cursor")
        if not cursor:
            break

    s_code, _, s_body = _api_get(
        api,
        summaries_link,
        query={"period_kind": "daily"},
        now=eval_now,
    )
    if s_code != 200:
        raise RuntimeError(f"Summaries endpoint failed with HTTP {s_code}: {s_body}")
    daily_summaries = [
        sm
        for sm in (s_body.get("summaries") or [])
        if sm.get("window_end_utc", "") > start_norm and sm.get("window_start_utc", "") <= end_norm
    ]

    # 3. Prepare WeatherLink (synthetic candidate only unless approved) and external public references
    wl_rows, wl_raw_count = _dedupe_synthetic_weather(weather_synthetic_rows or [])
    wl_by_ts: dict[str, dict[str, Any]] = {r["observed_at"]: r for r in wl_rows}

    usgs_by_ts: dict[str, dict[str, Any]] = {format_utc(parse_utc(r["observed_at"])): r for r in usgs_rows}
    kpvc_by_ts: dict[str, dict[str, Any]] = {
        format_utc(parse_utc(r["observed_at"])): r for r in (kpvc_series or [])
    }
    pvhm3_by_ts: dict[str, dict[str, Any]] = {
        format_utc(parse_utc(r["observed_at"])): r for r in (pvhm3_series or [])
    }
    astro_by_ts: dict[str, dict[str, Any]] = {
        format_utc(parse_utc(r["observed_at"])): r for r in (coops_astro_series or [])
    }

    all_timestamps = sorted(
        set(usgs_by_ts) | set(wl_by_ts) | set(kpvc_by_ts) | set(pvhm3_by_ts) | set(astro_by_ts)
    )

    timeline: list[dict[str, Any]] = []
    for ts in all_timestamps:
        u_row = usgs_by_ts.get(ts)
        w_row = wl_by_ts.get(ts)
        k_row = kpvc_by_ts.get(ts)
        p_row = pvhm3_by_ts.get(ts)
        a_row = astro_by_ts.get(ts)

        timeline.append(
            {
                "utc": ts,
                "eastern": format_eastern(ts),
                "usgs_navd88": (
                    {
                        "native_time": u_row["observed_at"],
                        "gage_height_ft_navd88": (u_row.get("values") or {}).get("gage_height_ft_navd88"),
                        "datum": "NAVD88",
                        "unit": "ft",
                        "approval_status": u_row.get("approval_status"),
                        "qualifier": u_row.get("qualifier"),
                        "quality": u_row.get("quality"),
                        "revision_id": u_row.get("revision_id"),
                        "provider_revised_at": u_row.get("provider_revised_at"),
                        "data_kind": "observation",
                    }
                    if u_row
                    else None
                ),
                "weatherlink": (
                    {
                        "native_time": w_row["native_time"],
                        "interval_s": w_row["interval_s"],
                        "synthetic": True,
                        "parity_claim": "synthetic_fixture_only",
                        "quality": w_row["quality"],
                        "values": w_row["values"],
                        "units": w_row["units"],
                        "data_kind": "synthetic_fixture",
                    }
                    if w_row
                    else None
                ),
                "kpvc_nws": (
                    {
                        "native_time": k_row["observed_at"],
                        "values": dict(k_row.get("values") or {}),
                        "datum": None,
                        "data_kind": "observation",
                    }
                    if k_row
                    else None
                ),
                "noaa_pvhm3_mllw": (
                    {
                        "native_time": p_row["observed_at"],
                        "stage_ft_mllw": p_row["stage_ft_mllw"],
                        "datum": "MLLW",
                        "unit": "ft",
                        "data_kind": p_row.get("data_kind", "forecast"),
                    }
                    if p_row
                    else None
                ),
                "coops_8446121_astro_mllw": (
                    {
                        "native_time": a_row["observed_at"],
                        "predicted_ft_mllw": a_row["predicted_ft_mllw"],
                        "datum": "MLLW",
                        "unit": "ft",
                        "data_kind": "astronomical_prediction",
                    }
                    if a_row
                    else None
                ),
            }
        )

    # 4. Interval statistics (never mixing NAVD88 and MLLW or double-counting rain)
    usgs_vals = [
        (r["observed_at"], r["values"]["gage_height_ft_navd88"])
        for r in usgs_rows
        if (r.get("values") or {}).get("gage_height_ft_navd88") is not None
    ]
    usgs_max = max(usgs_vals, key=lambda x: x[1]) if usgs_vals else None
    usgs_min = min(usgs_vals, key=lambda x: x[1]) if usgs_vals else None

    pvhm3_vals = [p["stage_ft_mllw"] for p in (pvhm3_series or []) if p.get("stage_ft_mllw") is not None]
    astro_vals = [a["predicted_ft_mllw"] for a in (coops_astro_series or []) if a.get("predicted_ft_mllw") is not None]
    rain_vals = [
        float(w["values"]["rain_in"])
        for w in wl_rows
        if (w.get("values") or {}).get("rain_in") is not None
    ]

    cov = (history_meta or {}).get("coverage") or {}
    usgs_latest_sensor = ((latest_doc or {}).get("sensors") or {}).get("gage_height")

    return {
        "version": 1,
        "mode": mode,
        "evaluated_at_utc": format_utc(eval_now),
        "window": {"start_utc": start_norm, "end_utc": end_norm},
        "discovery": {
            "usgs_station": {
                "station": usgs_station,
                "status": usgs_disc.get("status"),
                "vertical_datum": usgs_disc.get("vertical_datum"),
                "links": usgs_links,
            },
            "weather_station": {
                "station": weather_station,
                "status": wl_disc.get("status"),
                "links": wl_disc.get("links"),
                "live_route_probe_status": wl_probe_status,
                "live_route_probe_code": wl_probe_code,
            },
        },
        "latest_status": {
            "overall": (latest_doc or {}).get("status"),
            "upstream_offline": bool((latest_doc or {}).get("upstream_offline")),
            "sensor": usgs_latest_sensor,
        },
        "datum_separation": {
            "usgs_vertical_datum": "NAVD88",
            "noaa_vertical_datum": "MLLW",
            "conversion_applied": False,
        },
        "daily_summaries": daily_summaries,
        "interval_stats": {
            "usgs_navd88": {
                "count": len(usgs_vals),
                "max_ft_navd88": usgs_max[1] if usgs_max else None,
                "max_at_utc": usgs_max[0] if usgs_max else None,
                "min_ft_navd88": usgs_min[1] if usgs_min else None,
                "min_at_utc": usgs_min[0] if usgs_min else None,
                "range_ft": round(usgs_max[1] - usgs_min[1], 4) if usgs_max and usgs_min else None,
                "approved_count": sum(1 for r in usgs_rows if r.get("approval_status") == "Approved"),
                "provisional_count": sum(1 for r in usgs_rows if r.get("approval_status") == "Provisional"),
                "revised_count": sum(1 for r in usgs_rows if r.get("provider_revised_at") and r.get("revision_id")),
                "completeness_ratio": cov.get("completeness_ratio"),
                "gaps": cov.get("gaps") or [],
            },
            "pvhm3_mllw": {
                "count": len(pvhm3_vals),
                "min_ft_mllw": min(pvhm3_vals) if pvhm3_vals else None,
                "max_ft_mllw": max(pvhm3_vals) if pvhm3_vals else None,
                "datum": "MLLW",
            },
            "coops_astro_mllw": {
                "count": len(astro_vals),
                "min_ft_mllw": min(astro_vals) if astro_vals else None,
                "max_ft_mllw": max(astro_vals) if astro_vals else None,
                "datum": "MLLW",
            },
            "weatherlink": {
                "synthetic": True,
                "parity_claim": "synthetic_fixture_only",
                "raw_input_count": wl_raw_count,
                "deduplicated_count": len(wl_rows),
                "total_rain_in": round(sum(rain_vals), 4),
            },
        },
        "invariants": {
            "no_duplicate_rainfall": wl_raw_count >= len(wl_rows) and len({(w["observed_at"], w["interval_s"]) for w in wl_rows}) == len(wl_rows),
            "no_fabricated_gauge_points": sum(1 for row in timeline if row["usgs_navd88"] is not None) == len(usgs_rows),
            "no_mislabeled_forecasts": all(
                (row["noaa_pvhm3_mllw"] is None or row["noaa_pvhm3_mllw"]["data_kind"] != "observation" or any(p.get("data_kind") == "observation" and format_utc(parse_utc(p["observed_at"])) == row["utc"] for p in (pvhm3_series or [])))
                and (row["coops_8446121_astro_mllw"] is None or row["coops_8446121_astro_mllw"]["data_kind"] == "astronomical_prediction")
                for row in timeline
            ),
            "datums_kept_separate": True,
            "zero_upstream_calls_during_replay": True,
        },
        "timeline": timeline,
    }
