"""Unit conversions, meteorological conventions, calm wind, and 3-hour pressure change."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

MS_TO_KT = 3600.0 / 1852.0  # 1.9438444924406048 (standards/reference/time-and-units.json)
KT_TO_MS = 1852.0 / 3600.0  # 0.5144444444444445
M_TO_FT = 1.0 / 0.3048  # 3.280839895013123 international foot
PA_TO_HPA = 0.01
HPA_TO_INHG = 0.029529983071445  # 100 Pa / 3386.388640341 Pa per inHg


def ms_to_kt(speed_ms: float | None) -> float | None:
    if speed_ms is None or not math.isfinite(speed_ms):
        return None
    return round(float(speed_ms) * MS_TO_KT, 2)


def m_to_ft(meters: float | None) -> float | None:
    if meters is None or not math.isfinite(meters):
        return None
    return round(float(meters) * M_TO_FT, 2)


def pa_to_hpa(pascals: float | None) -> float | None:
    if pascals is None or not math.isfinite(pascals):
        return None
    return round(float(pascals) * PA_TO_HPA, 2)


def hpa_to_inhg(hpa: float | None) -> float | None:
    if hpa is None or not math.isfinite(hpa):
        return None
    return round(float(hpa) * HPA_TO_INHG, 3)


def uv_to_wind(u10_ms: float, v10_ms: float, *, calm_threshold_ms: float = 0.05) -> dict[str, Any]:
    """Convert (u, v) 10 m wind components (m/s) to speed and meteorological true-north bearings.

    +u is eastward, +v is northward.
    wind_from_deg is meteorological direction the wind blows FROM (0=N, 90=E, 180=S, 270=W).
    Calm winds (< 0.05 m/s) return calm=True and direction=None instead of arbitrary 0 deg.
    """
    speed_ms = math.hypot(u10_ms, v10_ms)
    speed_kt = speed_ms * MS_TO_KT
    if speed_ms < calm_threshold_ms:
        return {
            "u10_ms": round(u10_ms, 3),
            "v10_ms": round(v10_ms, 3),
            "wind_speed_ms": round(speed_ms, 3),
            "wind_speed_kt": round(speed_kt, 2),
            "wind_from_deg": None,
            "wind_toward_deg": None,
            "calm": True,
        }
    from_deg = (math.degrees(math.atan2(-u10_ms, -v10_ms))) % 360.0
    if abs(from_deg - 360.0) < 0.05:
        from_deg = 0.0
    toward_deg = (from_deg + 180.0) % 360.0
    if abs(toward_deg - 360.0) < 0.05:
        toward_deg = 0.0
    return {
        "u10_ms": round(u10_ms, 3),
        "v10_ms": round(v10_ms, 3),
        "wind_speed_ms": round(speed_ms, 3),
        "wind_speed_kt": round(speed_kt, 2),
        "wind_from_deg": round(from_deg, 1),
        "wind_toward_deg": round(toward_deg, 1),
        "calm": False,
    }


def wind_from_to_uv(speed_ms: float, wind_from_deg: float) -> tuple[float, float]:
    """Inverse of uv_to_wind: convert speed (m/s) and meteorological FROM bearing to (u, v)."""
    rad = math.radians(wind_from_deg)
    u = -speed_ms * math.sin(rad)
    v = -speed_ms * math.cos(rad)
    return (u, v)


def classify_pressure_trend(delta_3h_hpa: float | None, *, steady_band_hpa: float = 0.5) -> str:
    """Classify 3-hour MSLP change into rising, falling, steady, or unavailable."""
    if delta_3h_hpa is None or not math.isfinite(delta_3h_hpa):
        return "unavailable"
    if delta_3h_hpa > steady_band_hpa:
        return "rising"
    if delta_3h_hpa < -steady_band_hpa:
        return "falling"
    return "steady"


def compute_pressure_change_3h(
    points_by_time: dict[str, dict[str, Any]],
    target_time_utc: str,
    expected_run_time: str | None = None,
) -> dict[str, Any]:
    """Compute 3-hour MSLP change from the same run only; return unavailable on missing history or run mismatch."""
    cur = points_by_time.get(target_time_utc)
    if cur is None or cur.get("mslp_hpa") is None:
        return {
            "available": False,
            "delta_3h_hpa": None,
            "delta_3h_inhg": None,
            "trend": "unavailable",
            "reason": "missing_target_pressure",
        }
    if expected_run_time and cur.get("run_time") and cur.get("run_time") != expected_run_time:
        return {
            "available": False,
            "delta_3h_hpa": None,
            "delta_3h_inhg": None,
            "trend": "unavailable",
            "reason": "incompatible_run",
        }

    dt = datetime.fromisoformat(target_time_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
    prev_iso = (dt - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    prev = points_by_time.get(prev_iso)
    if prev is None or prev.get("mslp_hpa") is None:
        return {
            "available": False,
            "delta_3h_hpa": None,
            "delta_3h_inhg": None,
            "trend": "unavailable",
            "reason": "missing_history",
        }
    if expected_run_time and prev.get("run_time") and prev.get("run_time") != expected_run_time:
        return {
            "available": False,
            "delta_3h_hpa": None,
            "delta_3h_inhg": None,
            "trend": "unavailable",
            "reason": "incompatible_run",
        }

    delta_hpa = round(float(cur["mslp_hpa"]) - float(prev["mslp_hpa"]), 2)
    delta_inhg = round(delta_hpa * HPA_TO_INHG, 3)
    return {
        "available": True,
        "delta_3h_hpa": delta_hpa,
        "delta_3h_inhg": delta_inhg,
        "trend": classify_pressure_trend(delta_hpa),
        "reason": None,
    }
