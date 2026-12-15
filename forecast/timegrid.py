"""UTC timelines, America/New_York DST handling, and 15-minute cursor interpolation."""

from __future__ import annotations

import math
from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from .units import uv_to_wind, wind_from_to_uv

DISPLAY_TIMEZONE = "America/New_York"
NY_TZ = ZoneInfo(DISPLAY_TIMEZONE)


def parse_utc(stamp: str) -> datetime:
    """Parse an ISO-8601 UTC string ending in 'Z'."""
    if not isinstance(stamp, str) or not stamp.endswith("Z"):
        raise ValueError(f"Expected UTC ISO-8601 string ending in 'Z', got {stamp!r}")
    dt = datetime.fromisoformat(stamp[:-1] + "+00:00")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical UTC ISO-8601 ending in 'Z'."""
    if dt.tzinfo is None:
        raise ValueError("Naive datetime is forbidden")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_eastern(dt: datetime | str) -> dict[str, Any]:
    """Convert a UTC timestamp to America/New_York metadata including EST/EDT offset and fold."""
    utc_dt = parse_utc(dt) if isinstance(dt, str) else dt.astimezone(timezone.utc)
    et_dt = utc_dt.astimezone(NY_TZ)
    offset = et_dt.utcoffset() or timedelta(0)
    total_min = int(offset.total_seconds() // 60)
    sign = "+" if total_min >= 0 else "-"
    abs_min = abs(total_min)
    offset_str = f"{sign}{abs_min // 60:02d}:{abs_min % 60:02d}"
    return {
        "utc": format_utc(utc_dt),
        "eastern_iso": et_dt.isoformat(timespec="seconds"),
        "eastern_label": et_dt.strftime("%a %b %d, %I:%M %p ") + (et_dt.tzname() or "ET"),
        "tz_abbr": et_dt.tzname() or ("EDT" if total_min == -240 else "EST"),
        "utc_offset": offset_str,
        "fold": et_dt.fold,
    }


def parse_eastern_wall_time(local_str: str, *, fold: int = 0) -> datetime:
    """Resolve an Eastern wall time (YYYY-MM-DDTHH:MM:SS) to UTC, rejecting nonexistent DST times."""
    naive = datetime.fromisoformat(local_str)
    if naive.tzinfo is not None:
        raise ValueError("Expected wall-clock timestamp without offset")
    localized = naive.replace(tzinfo=NY_TZ, fold=fold)
    utc_dt = localized.astimezone(timezone.utc)
    roundtrip = utc_dt.astimezone(NY_TZ)
    if (roundtrip.year, roundtrip.month, roundtrip.day, roundtrip.hour, roundtrip.minute, roundtrip.second) != (
        naive.year,
        naive.month,
        naive.day,
        naive.hour,
        naive.minute,
        naive.second,
    ):
        raise ValueError(f"Nonexistent America/New_York local time during DST transition: {local_str}")
    return utc_dt


def map_window_to_utc(anchor_utc: datetime | str, window_hours: int) -> dict[str, Any]:
    """Map a 12, 24, or 48-hour Harbormaster Forecast view to UTC and 15-minute cursor ticks."""
    if window_hours not in (12, 24, 48):
        raise ValueError(f"window_hours must be 12, 24, or 48; got {window_hours}")
    start_dt = parse_utc(anchor_utc) if isinstance(anchor_utc, str) else anchor_utc.astimezone(timezone.utc)
    end_dt = start_dt + timedelta(hours=window_hours)
    steps = window_hours * 4
    cursor_ticks = [to_eastern(start_dt + timedelta(minutes=15 * i)) for i in range(steps + 1)]
    return {
        "window_hours": window_hours,
        "step_minutes": 15,
        "start_utc": format_utc(start_dt),
        "end_utc": format_utc(end_dt),
        "cursor_ticks": cursor_ticks,
    }


def _circular_lerp_deg(deg0: float, deg1: float, alpha: float) -> float:
    """Interpolate a directional angle on the circle using unit vector components."""
    u0 = math.sin(math.radians(deg0))
    v0 = math.cos(math.radians(deg0))
    u1 = math.sin(math.radians(deg1))
    v1 = math.cos(math.radians(deg1))
    u = (1.0 - alpha) * u0 + alpha * u1
    v = (1.0 - alpha) * v0 + alpha * v1
    if math.hypot(u, v) < 1e-9:
        return round(deg0 % 360.0, 1)
    return round(math.degrees(math.atan2(u, v)) % 360.0, 1)


def interpolate_at_cursor(
    native_times: list[str],
    values: list[Any],
    cursor_utc: datetime | str,
    *,
    kind: str = "scalar",
    native_step_seconds: int | None = None,
) -> dict[str, Any]:
    """Evaluate a native model series on a 15-minute cursor without hiding interpolation or gaps."""
    if len(native_times) != len(values) or not native_times:
        raise ValueError("native_times and values must be equal-length non-empty sequences")

    parsed_times = [parse_utc(t) for t in native_times]
    target = parse_utc(cursor_utc) if isinstance(cursor_utc, str) else cursor_utc.astimezone(timezone.utc)
    target_iso = format_utc(target)

    if target < parsed_times[0] or target > parsed_times[-1]:
        return {
            "available": False,
            "reason": "outside_horizon",
            "cursor_utc": target_iso,
            "interpolated": False,
            "method": "none",
            "native_step_seconds": native_step_seconds,
            "native_timestamps": native_times,
            "bracket_times": [],
            "value": None,
        }

    idx = bisect_left(parsed_times, target)
    if idx < len(parsed_times) and parsed_times[idx] == target:
        val = values[idx]
        if val is None:
            return {
                "available": False,
                "reason": "missing_native_value",
                "cursor_utc": target_iso,
                "interpolated": False,
                "method": "native_exact",
                "native_step_seconds": native_step_seconds,
                "native_timestamps": native_times,
                "bracket_times": [native_times[idx]],
                "value": None,
            }
        return {
            "available": True,
            "reason": None,
            "cursor_utc": target_iso,
            "interpolated": False,
            "method": "native_exact",
            "native_step_seconds": native_step_seconds,
            "native_timestamps": native_times,
            "bracket_times": [native_times[idx]],
            "value": val,
        }

    t0 = parsed_times[idx - 1]
    t1 = parsed_times[idx]
    v0 = values[idx - 1]
    v1 = values[idx]
    bracket = [native_times[idx - 1], native_times[idx]]
    if v0 is None or v1 is None:
        return {
            "available": False,
            "reason": "missing_bracket_value",
            "cursor_utc": target_iso,
            "interpolated": False,
            "method": "none",
            "native_step_seconds": native_step_seconds,
            "native_timestamps": native_times,
            "bracket_times": bracket,
            "value": None,
        }

    span = (t1 - t0).total_seconds()
    alpha = (target - t0).total_seconds() / span if span > 0 else 0.0

    if kind == "scalar":
        out_val: Any = round((1.0 - alpha) * float(v0) + alpha * float(v1), 3)
        method = "linear_15m_from_native"
    elif kind == "wind_vector":
        out_val = _interpolate_wind_dict(v0, v1, alpha)
        if out_val is None:
            return {
                "available": False,
                "reason": "missing_bracket_value",
                "cursor_utc": target_iso,
                "interpolated": False,
                "method": "none",
                "native_step_seconds": native_step_seconds,
                "native_timestamps": native_times,
                "bracket_times": bracket,
                "value": None,
            }
        method = "vector_linear_15m_from_native"
    elif kind == "wave_vector":
        out_val = _interpolate_wave_dict(v0, v1, alpha)
        if out_val is None:
            return {
                "available": False,
                "reason": "missing_bracket_value",
                "cursor_utc": target_iso,
                "interpolated": False,
                "method": "none",
                "native_step_seconds": native_step_seconds,
                "native_timestamps": native_times,
                "bracket_times": bracket,
                "value": None,
            }
        method = "vector_linear_15m_from_native"
    elif kind == "pressure":
        out_val = _interpolate_pressure_dict(v0, v1, alpha)
        if out_val is None:
            return {
                "available": False,
                "reason": "missing_bracket_value",
                "cursor_utc": target_iso,
                "interpolated": False,
                "method": "none",
                "native_step_seconds": native_step_seconds,
                "native_timestamps": native_times,
                "bracket_times": bracket,
                "value": None,
            }
        method = "linear_15m_from_native"
    else:
        raise ValueError(f"Unsupported interpolation kind: {kind}")

    return {
        "available": True,
        "reason": None,
        "cursor_utc": target_iso,
        "interpolated": True,
        "method": method,
        "native_step_seconds": native_step_seconds,
        "native_timestamps": native_times,
        "bracket_times": bracket,
        "value": out_val,
    }


def _interpolate_wind_dict(v0: dict[str, Any], v1: dict[str, Any], alpha: float) -> dict[str, Any] | None:
    if v0.get("u10_ms") is not None and v1.get("u10_ms") is not None and v0.get("v10_ms") is not None and v1.get("v10_ms") is not None:
        u = (1.0 - alpha) * float(v0["u10_ms"]) + alpha * float(v1["u10_ms"])
        v = (1.0 - alpha) * float(v0["v10_ms"]) + alpha * float(v1["v10_ms"])
    elif v0.get("wind_speed_kt") is not None and v1.get("wind_speed_kt") is not None:
        s0 = float(v0["wind_speed_kt"]) * (1852.0 / 3600.0)
        s1 = float(v1["wind_speed_kt"]) * (1852.0 / 3600.0)
        d0 = v0.get("wind_from_deg")
        d1 = v1.get("wind_from_deg")
        if d0 is None or d1 is None:
            return None
        u0, v0c = wind_from_to_uv(s0, float(d0))
        u1, v1c = wind_from_to_uv(s1, float(d1))
        u = (1.0 - alpha) * u0 + alpha * u1
        v = (1.0 - alpha) * v0c + alpha * v1c
    else:
        return None

    wind = uv_to_wind(u, v)
    gust = None
    if v0.get("wind_gust_kt") is not None and v1.get("wind_gust_kt") is not None:
        gust = round((1.0 - alpha) * float(v0["wind_gust_kt"]) + alpha * float(v1["wind_gust_kt"]), 2)
    wind["wind_gust_kt"] = gust
    return wind


def _interpolate_wave_dict(v0: dict[str, Any], v1: dict[str, Any], alpha: float) -> dict[str, Any] | None:
    if v0.get("wave_height_ft") is None or v1.get("wave_height_ft") is None:
        return None
    height_ft = round((1.0 - alpha) * float(v0["wave_height_ft"]) + alpha * float(v1["wave_height_ft"]), 2)
    period_s = None
    if v0.get("wave_period_s") is not None and v1.get("wave_period_s") is not None:
        period_s = round((1.0 - alpha) * float(v0["wave_period_s"]) + alpha * float(v1["wave_period_s"]), 2)
    dir_from = None
    dir_toward = None
    if v0.get("wave_from_deg") is not None and v1.get("wave_from_deg") is not None:
        dir_from = _circular_lerp_deg(float(v0["wave_from_deg"]), float(v1["wave_from_deg"]), alpha)
        dir_toward = round((dir_from + 180.0) % 360.0, 1)
    return {
        "wave_height_ft": height_ft,
        "wave_period_s": period_s,
        "wave_from_deg": dir_from,
        "wave_toward_deg": dir_toward,
    }


def _interpolate_pressure_dict(v0: dict[str, Any], v1: dict[str, Any], alpha: float) -> dict[str, Any] | None:
    if v0.get("mslp_hpa") is None or v1.get("mslp_hpa") is None:
        return None
    hpa = round((1.0 - alpha) * float(v0["mslp_hpa"]) + alpha * float(v1["mslp_hpa"]), 2)
    inhg = round(hpa * 0.029529983071445, 3)
    out: dict[str, Any] = {"mslp_hpa": hpa, "mslp_inhg": inhg}
    if v0.get("delta_3h_hpa") is not None and v1.get("delta_3h_hpa") is not None:
        dhpa = round((1.0 - alpha) * float(v0["delta_3h_hpa"]) + alpha * float(v1["delta_3h_hpa"]), 2)
        dinhg = round(dhpa * 0.029529983071445, 3)
        trend = "rising" if dhpa > 0.5 else ("falling" if dhpa < -0.5 else "steady")
        out.update({"delta_3h_hpa": dhpa, "delta_3h_inhg": dinhg, "trend": trend, "change_reason": None})
    else:
        out.update(
            {
                "delta_3h_hpa": None,
                "delta_3h_inhg": None,
                "trend": "unavailable",
                "change_reason": v1.get("change_reason") or v0.get("change_reason") or "missing_history",
            }
        )
    return out
