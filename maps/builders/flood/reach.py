"""4-connected min-heap Priority-Flood hydrological reach algorithm (#210)."""

from __future__ import annotations

import heapq
import math
import numpy as np

from maps.builders.flood.grid import GRID_SPECS


def sample_town_on_core_grid(town_arr: np.ndarray) -> np.ndarray:
    """Nearest-cell lookup of a 512x384 town grid onto 512x384 core cell centers."""
    t_spec = GRID_SPECS["town"]
    c_spec = GRID_SPECS["core"]
    xs = c_spec["xMin"] + (np.arange(c_spec["nx"]) + 0.5) * c_spec["dx"]
    zs = c_spec["zMin"] + (np.arange(c_spec["nz"]) + 0.5) * c_spec["dz"]
    cols = np.clip(np.floor((xs - t_spec["xMin"]) / t_spec["dx"]).astype(np.int32), 0, t_spec["nx"] - 1)
    rows = np.clip(np.floor((zs - t_spec["zMin"]) / t_spec["dz"]).astype(np.int32), 0, t_spec["nz"] - 1)
    return town_arr[np.ix_(rows, cols)]


def compute_priority_flood_reach(
    dem_navd88: np.ndarray,
    border_seed: np.ndarray | None = None,
    *,
    seed_threshold_ft: float = -3.0,
) -> np.ndarray:
    """Compute static 4-connected min-heap Priority-Flood reach matching MacMillan exactly.

    Seeds outer border cells where DEM <= seed_threshold_ft (-3.0 ft NAVD88), or from
    border_seed (town reach projected onto core boundary). Non-finite cells stay NaN.
    """
    H, W = dem_navd88.shape
    n = H * W
    dem_l = [float(v) for v in dem_navd88.reshape(-1)]
    vis = bytearray(n)
    reach = [math.nan] * n
    hq: list[tuple[float, int]] = []
    heappush = heapq.heappush
    heappop = heapq.heappop

    def seed_cell(r: int, c: int) -> None:
        i = r * W + c
        if vis[i]:
            return
        dv = dem_l[i]
        if not math.isfinite(dv):
            return
        if border_seed is not None:
            sv = float(border_seed[r, c])
            if not math.isfinite(sv) or sv >= 1e8:
                return
            if dv > sv:
                sv = dv
        else:
            if dv > seed_threshold_ft:
                return
            sv = dv
        vis[i] = 1
        reach[i] = sv
        heappush(hq, (sv, i))

    for r in range(H):
        seed_cell(r, 0)
        seed_cell(r, W - 1)
    for c in range(1, W - 1):
        seed_cell(0, c)
        seed_cell(H - 1, c)

    while hq:
        wl, idx = heappop(hq)
        r = idx // W
        c = idx - r * W
        if r > 0:
            ni = idx - W
            if not vis[ni]:
                dv = dem_l[ni]
                if math.isfinite(dv):
                    vis[ni] = 1
                    nwl = wl if wl > dv else dv
                    reach[ni] = nwl
                    heappush(hq, (nwl, ni))
        if r + 1 < H:
            ni = idx + W
            if not vis[ni]:
                dv = dem_l[ni]
                if math.isfinite(dv):
                    vis[ni] = 1
                    nwl = wl if wl > dv else dv
                    reach[ni] = nwl
                    heappush(hq, (nwl, ni))
        if c > 0:
            ni = idx - 1
            if not vis[ni]:
                dv = dem_l[ni]
                if math.isfinite(dv):
                    vis[ni] = 1
                    nwl = wl if wl > dv else dv
                    reach[ni] = nwl
                    heappush(hq, (nwl, ni))
        if c + 1 < W:
            ni = idx + 1
            if not vis[ni]:
                dv = dem_l[ni]
                if math.isfinite(dv):
                    vis[ni] = 1
                    nwl = wl if wl > dv else dv
                    reach[ni] = nwl
                    heappush(hq, (nwl, ni))

    out = np.array(reach, dtype=np.float64).reshape((H, W))
    valid = np.isfinite(dem_navd88) & np.isfinite(out)
    out[valid] = np.maximum(out[valid], dem_navd88[valid])
    return out


def count_disconnected_depressions(dem_navd88: np.ndarray, reach_navd88: np.ndarray) -> int:
    """Count finite cells where reach elevation strictly exceeds bare-earth DEM (disconnected depressions)."""
    valid = np.isfinite(dem_navd88) & np.isfinite(reach_navd88)
    return int(np.sum(reach_navd88[valid] > (dem_navd88[valid] + 1e-9)))
