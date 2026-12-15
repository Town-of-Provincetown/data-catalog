"""Shared HTTP fetcher, rate limiter, byte-range GRIB2 helpers, and grid subsetters."""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from typing import Any

import eccodes
import numpy as np
from scipy.spatial import cKDTree

USER_AGENT = "TownOfProvincetown-DataCatalog/1.0 (+https://town-of-provincetown.github.io/data-catalog/)"

_LAST_CALL: dict[str, float] = defaultdict(float)
_RATE_LOCK = threading.Lock()


class ProviderFetchError(RuntimeError):
    """Raised when an upstream provider fails after retries or returns invalid data."""


def _respect_rate_limit(host_key: str, min_interval_seconds: float) -> None:
    if min_interval_seconds <= 0:
        return
    with _RATE_LOCK:
        now = time.monotonic()
        elapsed = now - _LAST_CALL[host_key]
        if elapsed < min_interval_seconds:
            time.sleep(min_interval_seconds - elapsed)
        _LAST_CALL[host_key] = time.monotonic()


def fetch_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = 12,
    retries: int = 4,
    backoff_seconds: tuple[float, ...] = (0.4, 1.0, 2.0, 4.0),
    rate_limit_key: str = "default",
    min_interval_seconds: float = 0.05,
) -> bytes:
    req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    last_exc: Exception | None = None
    for attempt in range(retries):
        _respect_rate_limit(rate_limit_key, min_interval_seconds)
        req = urllib.request.Request(url, headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt + 1 < retries:
                delay = backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                time.sleep(delay)
                continue
            raise ProviderFetchError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt + 1 < retries:
                delay = backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                time.sleep(delay)
                continue
            raise ProviderFetchError(f"Network error fetching {url}: {exc}") from exc
    raise ProviderFetchError(f"Failed fetching {url}: {last_exc}")


def fetch_text(url: str, **kwargs: Any) -> str:
    return fetch_bytes(url, **kwargs).decode("utf-8", errors="replace")


def fetch_json(url: str, **kwargs: Any) -> Any:
    return json.loads(fetch_text(url, **kwargs))


def head_ok(url: str, *, timeout: int = 15, rate_limit_key: str = "default", min_interval_seconds: float = 0.02) -> bool:
    _respect_rate_limit(rate_limit_key, min_interval_seconds)
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def parse_noaa_idx(idx_text: str) -> list[dict[str, Any]]:
    """Parse NOAA .idx byte-range table into entries with variable, level, start, end."""
    lines = [ln.strip() for ln in idx_text.splitlines() if ln.strip()]
    entries: list[dict[str, Any]] = []
    for i, line in enumerate(lines):
        parts = line.split(":")
        if len(parts) < 6:
            continue
        start = int(parts[1])
        end = int(lines[i + 1].split(":")[1]) - 1 if i + 1 < len(lines) else None
        entries.append(
            {
                "msg_num": parts[0],
                "start": start,
                "end": end,
                "date_tag": parts[2],
                "var": parts[3],
                "level": parts[4],
                "forecast": parts[5],
                "key": f"{parts[3]}:{parts[4]}",
            }
        )
    return entries


def fetch_noaa_idx_messages(
    grib_url: str,
    idx_entries: list[dict[str, Any]],
    wanted_keys: set[str],
    *,
    rate_limit_key: str = "noaa",
) -> dict[str, bytes]:
    """Fetch each wanted GRIB2 message by exact byte range."""
    selected = [e for e in idx_entries if e["key"] in wanted_keys]
    out: dict[str, bytes] = {}
    for entry in selected:
        byte_range = f"bytes={entry['start']}-{entry['end'] if entry['end'] is not None else ''}"
        out[entry["key"]] = fetch_bytes(
            grib_url,
            headers={"Range": byte_range},
            rate_limit_key=rate_limit_key,
        )
    return out


def decode_grib2_message(raw_bytes: bytes) -> dict[str, Any]:
    """Decode one GRIB2 message with eccodes, returning normalized longitudes, latitudes, and 2D/1D values."""
    gid = eccodes.codes_new_from_message(raw_bytes)
    try:
        eccodes.codes_set(gid, "missingValue", float("nan"))
        short_name = eccodes.codes_get(gid, "shortName")
        grid_type = eccodes.codes_get(gid, "gridType")
        data_date = int(eccodes.codes_get(gid, "dataDate"))
        data_time = int(eccodes.codes_get(gid, "dataTime"))
        step_range = str(eccodes.codes_get(gid, "stepRange"))
        values = np.asarray(eccodes.codes_get_values(gid), dtype=np.float64)
        missing_val = float(eccodes.codes_get(gid, "missingValue"))
        bitmap = int(eccodes.codes_get(gid, "bitmapPresent"))
        if bitmap:
            values = np.where(np.isclose(values, missing_val) | (values >= 9.999e19), np.nan, values)
        else:
            values = np.where(values >= 9.999e19, np.nan, values)

        meta: dict[str, Any] = {
            "shortName": short_name,
            "gridType": grid_type,
            "dataDate": data_date,
            "dataTime": data_time,
            "stepRange": step_range,
        }

        if grid_type == "regular_ll":
            ni = int(eccodes.codes_get(gid, "Ni"))
            nj = int(eccodes.codes_get(gid, "Nj"))
            lat_first = float(eccodes.codes_get(gid, "latitudeOfFirstGridPointInDegrees"))
            lat_last = float(eccodes.codes_get(gid, "latitudeOfLastGridPointInDegrees"))
            lon_first = float(eccodes.codes_get(gid, "longitudeOfFirstGridPointInDegrees"))
            lon_last = float(eccodes.codes_get(gid, "longitudeOfLastGridPointInDegrees"))
            di = float(eccodes.codes_get(gid, "iDirectionIncrementInDegrees"))
            dj = float(eccodes.codes_get(gid, "jDirectionIncrementInDegrees"))
            j_pos = int(eccodes.codes_get(gid, "jScansPositively"))
            i_neg = int(eccodes.codes_get(gid, "iScansNegatively"))

            lats = np.linspace(lat_first, lat_last, nj)
            # Handle 0..360 vs -180..180 wrapping cleanly
            if i_neg:
                lons = lon_first - np.arange(ni) * di
            else:
                lons = lon_first + np.arange(ni) * di
            lons = ((lons + 180.0) % 360.0) - 180.0

            grid2d = values.reshape((nj, ni))
            if lats[0] > lats[-1]:
                lats = lats[::-1]
                grid2d = grid2d[::-1, :]
            lon_order = np.argsort(lons)
            lons = lons[lon_order]
            grid2d = grid2d[:, lon_order]

            meta.update({"ni": ni, "nj": nj, "di": di, "dj": dj, "j_pos": j_pos, "lon_last": lon_last})
            return {"kind": "regular_ll", "lons": lons, "lats": lats, "grid": grid2d, "meta": meta}

        # Unstructured or projected grid (e.g. HRRR lambert or ICON unstructured_grid)
        if grid_type == "lambert":
            meta["uvRelativeToGrid"] = int(eccodes.codes_get(gid, "uvRelativeToGrid"))
            meta["LoVInDegrees"] = float(eccodes.codes_get(gid, "LoVInDegrees"))
            meta["Latin1InDegrees"] = float(eccodes.codes_get(gid, "Latin1InDegrees"))
            meta["Latin2InDegrees"] = float(eccodes.codes_get(gid, "Latin2InDegrees"))
            meta["ni"] = int(eccodes.codes_get(gid, "Ni"))
            meta["nj"] = int(eccodes.codes_get(gid, "Nj"))
            lats = np.asarray(eccodes.codes_get_array(gid, "latitudes"), dtype=np.float64)
            lons = np.asarray(eccodes.codes_get_array(gid, "longitudes"), dtype=np.float64)
            lons = ((lons + 180.0) % 360.0) - 180.0
            return {"kind": "projected", "lons": lons, "lats": lats, "values": values, "meta": meta}

        return {"kind": "unstructured", "values": values, "meta": meta}
    finally:
        eccodes.codes_release(gid)


def unit_sphere_xyz(lons_deg: np.ndarray, lats_deg: np.ndarray) -> np.ndarray:
    """Convert lon/lat arrays in degrees to 3D unit sphere vectors for distortion-free KD-tree queries."""
    rlon = np.radians(lons_deg)
    rlat = np.radians(lats_deg)
    clat = np.cos(rlat)
    return np.column_stack([clat * np.cos(rlon), clat * np.sin(rlon), np.sin(rlat)])


def build_spherical_kdtree(lons_deg: np.ndarray, lats_deg: np.ndarray) -> cKDTree:
    return cKDTree(unit_sphere_xyz(lons_deg, lats_deg))


def query_kdtree(
    tree: cKDTree,
    target_lons: np.ndarray,
    target_lats: np.ndarray,
    *,
    max_chord_dist: float | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Query nearest grid index and in-domain mask using spherical chord distance."""
    pts = unit_sphere_xyz(target_lons, target_lats)
    dist, idx = tree.query(pts)
    if max_chord_dist is not None:
        mask = dist <= max_chord_dist
    else:
        mask = np.ones(len(target_lons), dtype=bool)
    return idx, mask


def sample_regular_ll(
    lons: np.ndarray,
    lats: np.ndarray,
    grid: np.ndarray,
    target_lons: np.ndarray,
    target_lats: np.ndarray,
    *,
    mode: str = "bilinear",
) -> np.ndarray:
    """Sample a sorted ascending regular lat-lon grid at arbitrary target (lon, lat) coordinates.

    For mode='bilinear', falls back to nearest valid cell only if mode='bilinear_strict' is not set;
    for ocean/wave grids, use mode='nearest' or 'bilinear_no_land_bleed' so land cells stay NaN!
    """
    nlon = len(lons)
    nlat = len(lats)
    out = np.full(len(target_lons), np.nan, dtype=np.float64)

    for k, (tlon, tlat) in enumerate(zip(target_lons, target_lats)):
        tlon_norm = ((tlon + 180.0) % 360.0) - 180.0
        if tlat < lats[0] - 1e-6 or tlat > lats[-1] + 1e-6:
            continue
        tlat_clamped = float(np.clip(tlat, lats[0], lats[-1]))

        j1 = int(np.searchsorted(lats, tlat_clamped, side="right"))
        j0 = max(0, min(j1 - 1, nlat - 2))
        j1 = min(nlat - 1, j0 + 1)
        wy = 0.0 if j1 == j0 else (tlat_clamped - lats[j0]) / (lats[j1] - lats[j0])

        # Handle wrap-around across [-180, +180)
        if tlon_norm < lons[0]:
            i0, i1 = nlon - 1, 0
            span = (lons[0] + 360.0) - lons[-1]
            wx = ((tlon_norm + 360.0) - lons[-1]) / span if span > 0 else 0.0
        elif tlon_norm >= lons[-1]:
            i0, i1 = nlon - 1, 0
            span = (lons[0] + 360.0) - lons[-1]
            wx = (tlon_norm - lons[-1]) / span if span > 0 else 0.0
        else:
            i1 = int(np.searchsorted(lons, tlon_norm, side="right"))
            i0 = max(0, min(i1 - 1, nlon - 1))
            i1 = min(nlon - 1, i0 + 1)
            span = lons[i1] - lons[i0]
            wx = (tlon_norm - lons[i0]) / span if span > 0 else 0.0

        if mode == "nearest":
            ni = i0 if wx < 0.5 else i1
            nj = j0 if wy < 0.5 else j1
            out[k] = grid[nj, ni]
            continue

        c00 = grid[j0, i0]
        c10 = grid[j0, i1]
        c01 = grid[j1, i0]
        c11 = grid[j1, i1]
        corners = np.array([c00, c10, c01, c11], dtype=np.float64)
        weights = np.array(
            [(1 - wx) * (1 - wy), wx * (1 - wy), (1 - wx) * wy, wx * wy],
            dtype=np.float64,
        )
        if mode == "bilinear_ocean":
            # Mask as NaN if nearest corner is land/NaN, otherwise average valid corners
            ni = i0 if wx < 0.5 else i1
            nj = j0 if wy < 0.5 else j1
            if np.isnan(grid[nj, ni]):
                out[k] = np.nan
            else:
                valid = ~np.isnan(corners)
                out[k] = float(np.sum(corners[valid] * weights[valid]) / np.sum(weights[valid]))
        else:
            if np.all(~np.isnan(corners)):
                out[k] = float(np.sum(corners * weights))
            elif np.any(~np.isnan(corners)):
                valid = ~np.isnan(corners)
                out[k] = float(np.sum(corners[valid] * weights[valid]) / np.sum(weights[valid]))
    return out


def rotate_lcc_wind_to_earth(
    u_grid: np.ndarray,
    v_grid: np.ndarray,
    lons_deg: np.ndarray,
    *,
    lov_deg: float = -97.5,
    latin1_deg: float = 38.5,
    latin2_deg: float = 38.5,
) -> tuple[np.ndarray, np.ndarray]:
    """Rotate grid-relative Lambert Conformal Conic wind (u, v) to true East/North components."""
    lov = ((lov_deg + 180.0) % 360.0) - 180.0
    lons_norm = ((lons_deg + 180.0) % 360.0) - 180.0
    if abs(latin1_deg - latin2_deg) < 1e-6:
        cone = math.sin(math.radians(latin1_deg))
    else:
        lat1 = math.radians(latin1_deg)
        lat2 = math.radians(latin2_deg)
        cone = math.log(math.cos(lat1) / math.cos(lat2)) / math.log(
            math.tan(math.pi / 4.0 + lat2 / 2.0) / math.tan(math.pi / 4.0 + lat1 / 2.0)
        )
    dlon = ((lons_norm - lov + 180.0) % 360.0) - 180.0
    alpha = cone * np.radians(dlon)
    ca = np.cos(alpha)
    sa = np.sin(alpha)
    u_earth = u_grid * ca + v_grid * sa
    v_earth = -u_grid * sa + v_grid * ca
    return u_earth, v_earth
