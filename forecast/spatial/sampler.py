"""Null-safe spatial grid sampling, wind rotation, circular lerp, and 3h pressure tendency."""

from __future__ import annotations

import math
from typing import Any

HRRR_DOMAIN_BBOX = (-134.1, 21.14, -60.92, 52.62)  # west, south, east, north


def rotate_hrrr_wind_lcc_to_earth(
    u_lcc: float,
    v_lcc: float,
    lon_deg: float,
    *,
    rotcon: float = math.sin(math.radians(38.5)),
    lon_xx: float = -97.5,
) -> tuple[float, float]:
    """Rotate grid-relative HRRR LCC (u, v) to Earth-relative (u_east, v_north)."""
    angle = rotcon * math.radians(lon_deg - lon_xx)
    sinx = math.sin(angle)
    cosx = math.cos(angle)
    u_earth = cosx * u_lcc + sinx * v_lcc
    v_earth = -sinx * u_lcc + cosx * v_lcc
    return (u_earth, v_earth)


def is_outside_model_coverage(model_id: str, lon: float, lat: float) -> bool:
    """Return True when (lon, lat) falls outside the model's geographic domain."""
    if not (math.isfinite(lon) and math.isfinite(lat)):
        return True
    if model_id == "hrrr":
        w, s, e, n = HRRR_DOMAIN_BBOX
        return lon < w or lon > e or lat < s or lat > n
    return lon < -180.0 or lon > 180.0 or lat < -90.0 or lat > 90.0


def circular_lerp_deg(d0: float, d1: float, alpha: float) -> float:
    """Shortest-arc circular interpolation in [0, 360) degrees."""
    r0 = math.radians(d0)
    r1 = math.radians(d1)
    u = (1.0 - alpha) * math.sin(r0) + alpha * math.sin(r1)
    v = (1.0 - alpha) * math.cos(r0) + alpha * math.cos(r1)
    if math.hypot(u, v) < 1e-9:
        return round(((d0 % 360.0) + 360.0) % 360.0, 2) + 0.0
    deg = (math.degrees(math.atan2(u, v)) + 360.0) % 360.0
    return round(deg, 2) + 0.0


def _bracket_index(axis: list[float], val: float) -> tuple[int, int, float] | None:
    if len(axis) < 2:
        return None
    asc = axis[-1] > axis[0]
    lo = axis[0] if asc else axis[-1]
    hi = axis[-1] if asc else axis[0]
    if val < lo - 1e-9 or val > hi + 1e-9:
        return None
    val = min(max(val, lo), hi)
    for i in range(len(axis) - 1):
        a, b = axis[i], axis[i + 1]
        if (asc and a <= val <= b) or (not asc and a >= val >= b):
            span = b - a
            t = 0.0 if abs(span) < 1e-12 else (val - a) / span
            return (i, i + 1, t)
    return None


def sample_grid_bilinear(
    longitudes: list[float],
    latitudes: list[float],
    grid_flat: list[float | None],
    lon: float,
    lat: float,
    *,
    is_circular_deg: bool = False,
    model_id: str | None = None,
) -> float | None:
    """Strictly null-safe bilinear sampler (returns None if any corner is null or outside coverage)."""
    if model_id and is_outside_model_coverage(model_id, lon, lat):
        return None
    ix = _bracket_index(longitudes, lon)
    iy = _bracket_index(latitudes, lat)
    if ix is None or iy is None:
        return None
    c0, c1, tx = ix
    r0, r1, ty = iy
    ncols = len(longitudes)
    v00 = grid_flat[r0 * ncols + c0]
    v10 = grid_flat[r0 * ncols + c1]
    v01 = grid_flat[r1 * ncols + c0]
    v11 = grid_flat[r1 * ncols + c1]
    if any(v is None or not math.isfinite(float(v)) for v in (v00, v10, v01, v11)):
        return None
    f00, f10, f01, f11 = float(v00), float(v10), float(v01), float(v11)
    if is_circular_deg:
        top = circular_lerp_deg(f00, f10, tx)
        bot = circular_lerp_deg(f01, f11, tx)
        val = circular_lerp_deg(top, bot, ty)
        return round(val, 2) + 0.0
    top = (1.0 - tx) * f00 + tx * f10
    bot = (1.0 - tx) * f01 + tx * f11
    val = (1.0 - ty) * top + ty * bot
    res = round(val, 3)
    return 0.0 if res == 0.0 else res


def compute_mslp_tendency_3h(
    series_hpa: list[float | None],
    valid_times: list[str],
    idx: int,
    run_id: str,
    *,
    prev_run_id: str | None = None,
) -> dict[str, Any]:
    """Compute same-run 3h MSLP change (t - t-3h) with zero -0.0 and explicit unavailability reasons."""
    if prev_run_id is not None and prev_run_id != run_id:
        return {"available": False, "delta_3h_hpa": None, "reason": "incompatible_run"}
    if idx <= 0 or idx >= len(series_hpa) or idx >= len(valid_times):
        return {"available": False, "delta_3h_hpa": None, "reason": "missing_history"}
    from datetime import datetime

    t_cur = datetime.fromisoformat(valid_times[idx].replace("Z", "+00:00"))
    target_ts = t_cur.timestamp() - 10800.0
    prev_idx = None
    for j in range(idx - 1, -1, -1):
        tj = datetime.fromisoformat(valid_times[j].replace("Z", "+00:00")).timestamp()
        if abs(tj - target_ts) <= 60.0:
            prev_idx = j
            break
    if prev_idx is None:
        return {"available": False, "delta_3h_hpa": None, "reason": "missing_history"}
    cur_val = series_hpa[idx]
    prev_val = series_hpa[prev_idx]
    if cur_val is None or prev_val is None:
        return {"available": False, "delta_3h_hpa": None, "reason": "missing_value"}
    delta = round(float(cur_val) - float(prev_val), 2)
    if delta == 0.0:
        delta = 0.0
    return {"available": True, "delta_3h_hpa": delta, "reason": None}


def compare_with_provider_samples(
    view_payload: dict[str, Any],
    field_name: str,
    step_index: int,
    samples: list[dict[str, Any]],
    *,
    tolerance: float = 0.25,
    is_circular_deg: bool = False,
) -> dict[str, Any]:
    """Compare bilinearly sampled spatial field against provider station/grid samples."""
    grid = view_payload["grid"]
    grid_flat = view_payload["data"][field_name][step_index]
    model_id = view_payload.get("_model_id")
    checked = 0
    max_abs_err = 0.0
    mismatches: list[dict[str, Any]] = []
    for sample in samples:
        lon = float(sample["lon"])
        lat = float(sample["lat"])
        expected = sample.get("expected")
        sampled = sample_grid_bilinear(
            grid["longitudes"],
            grid["latitudes"],
            grid_flat,
            lon,
            lat,
            is_circular_deg=is_circular_deg,
            model_id=model_id,
        )
        checked += 1
        if expected is None and sampled is None:
            continue
        if expected is None or sampled is None:
            mismatches.append({"lon": lon, "lat": lat, "expected": expected, "sampled": sampled})
            continue
        if is_circular_deg:
            err = abs((sampled - expected + 180.0) % 360.0 - 180.0)
        else:
            err = abs(float(sampled) - float(expected))
        max_abs_err = max(max_abs_err, err)
        if err > tolerance:
            mismatches.append({"lon": lon, "lat": lat, "expected": expected, "sampled": sampled, "error": err})
    return {
        "checked": checked,
        "passed": len(mismatches) == 0,
        "max_abs_err": round(max_abs_err, 4),
        "mismatches": mismatches,
    }
