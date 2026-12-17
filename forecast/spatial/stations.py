"""Observation normalizers keeping station readings distinct from gridded forecast models."""

from __future__ import annotations

import math
from typing import Any

KNOWN_STATION_CAVEATS: dict[str, dict[str, Any]] = {
    "observations.provincetown-ma.gov": {
        "status": "unavailable",
        "detail": "DNS NXDOMAIN and no CORS header; cannot be fetched directly by browser clients.",
        "fallback": "Degrade cleanly to missing observation notice without cross-datum or synthetic substitution.",
    },
    "ndbc_44018": {
        "status": "offline_or_no_cors",
        "detail": "www.ndbc.noaa.gov returns HTTP 404 for 44018 realtime2 and omits CORS headers.",
        "fallback": "Report station unavailable explicitly; never extrapolate neighboring stations.",
    },
    "ndbc_44029": {
        "status": "partial_wtmp_only",
        "detail": "NDBC 44029 reports water temperature (WTMP) only without wind/wave fields and omits CORS headers.",
        "fallback": "Surface partial availability cleanly; never substitute wind/wave values.",
    },
    "pvhm3": {
        "status": "active_with_sentinel_mask",
        "datum": "MLLW",
        "epoch": "1983-2001",
        "detail": "NOAA NWPS PVHM3 uses -999/-9999 sentinel values for missing slots; mask <= -900 to null.",
    },
    "usgs_macmillan": {
        "status": "active",
        "datum": "NAVD88",
        "epoch": "1988",
        "detail": "V4 USGS gauge reports water level in ft NAVD88 (kept separate from MLLW unless explicitly converted).",
    },
}


def _finite_or_none(val: Any, *, sentinel_floor: float = -900.0) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num <= sentinel_floor:
        return None
    return num


def normalize_usgs_observation(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a V4 USGS MacMillan Pier gauge observation strictly in NAVD88."""
    stage_ft = _finite_or_none(raw.get("water_level_ft") if "water_level_ft" in raw else raw.get("value"))
    return {
        "station_id": str(raw.get("station_id") or "usgs-macmillan"),
        "data_kind": "observation",
        "synthetic": False,
        "valid_time": raw.get("valid_time") or raw.get("observed_at"),
        "datum": "NAVD88",
        "epoch": "1988",
        "units": "ft",
        "value": stage_ft,
        "available": stage_ft is not None,
    }


def normalize_pvhm3_observation(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize NOAA NWPS PVHM3 reading in MLLW (1983-2001), masking -999/-9999 sentinels."""
    stage_ft = _finite_or_none(raw.get("primary") if "primary" in raw else raw.get("stage_ft_mllw"))
    return {
        "station_id": "PVHM3",
        "data_kind": "observation",
        "synthetic": False,
        "valid_time": raw.get("validTime") or raw.get("valid_time"),
        "datum": "MLLW",
        "epoch": "1983-2001",
        "units": "ft",
        "value": stage_ft,
        "available": stage_ft is not None,
    }


def normalize_kpvc_metar(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize KPVC METAR observation with explicit null gusts when omitted."""
    wind_kt = _finite_or_none(raw.get("wind_speed_kt"), sentinel_floor=-1.0)
    gust_kt = _finite_or_none(raw.get("wind_gust_kt"), sentinel_floor=-1.0)
    dir_deg = _finite_or_none(raw.get("wind_from_deg"), sentinel_floor=-1.0)
    mslp_hpa = _finite_or_none(raw.get("mslp_hpa"), sentinel_floor=800.0)
    return {
        "station_id": "KPVC",
        "data_kind": "observation",
        "synthetic": False,
        "valid_time": raw.get("valid_time") or raw.get("observed_at"),
        "wind_speed_kt": wind_kt,
        "wind_gust_kt": gust_kt,
        "wind_from_deg": dir_deg,
        "mslp_hpa": mslp_hpa,
        "gust_reported": gust_kt is not None,
        "available": any(v is not None for v in (wind_kt, dir_deg, mslp_hpa)),
    }
