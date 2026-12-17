"""EPSG:2249 Town-World grid encoding/decoding (-32768 nodata before scaling)."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

E0_FTUS: float = 1013485.78
N0_FTUS: float = 2846356.57
SCALE_I16_FT: float = 0.02
OFFSET_FT: float = 0.0
NODATA_I16: int = -32768

GRID_SPECS: dict[str, dict[str, Any]] = {
    "town": {
        "id": "town",
        "label": "Town Core (Full Peninsula)",
        "nx": 512,
        "nz": 384,
        "xMin": -20000.0,
        "xMax": 12000.0,
        "zMin": -14000.0,
        "zMax": 10000.0,
        "dx": 62.5,
        "dz": 62.5,
        "bounds_wgs84": [-70.258642, 42.022922, -70.139403, 42.090262],
    },
    "core": {
        "id": "core",
        "label": "Urban Waterfront",
        "nx": 512,
        "nz": 384,
        "xMin": -8000.0,
        "xMax": 8000.0,
        "zMin": -6000.0,
        "zMax": 6000.0,
        "dx": 31.25,
        "dz": 31.25,
        "bounds_wgs84": [-70.214095, 42.034171, -70.154509, 42.067774],
    },
}


def town_to_sp(x: float, z: float) -> tuple[float, float]:
    return (E0_FTUS + x, N0_FTUS - z)


def decode_int16_grid(
    raw_bytes: bytes,
    *,
    nx: int = 512,
    nz: int = 384,
    scale_ft: float = SCALE_I16_FT,
    offset_ft: float = OFFSET_FT,
    nodata: int = NODATA_I16,
) -> np.ndarray:
    """Decode little-endian int16 binary grid, masking NODATA before scaling."""
    arr = np.frombuffer(raw_bytes, dtype="<i2")
    if arr.size != nx * nz:
        raise ValueError(f"Expected {nx * nz} int16 cells, got {arr.size}")
    arr2d = arr.reshape((nz, nx))
    out = np.full((nz, nx), np.nan, dtype=np.float64)
    valid = arr2d != nodata
    out[valid] = arr2d[valid].astype(np.float64) * scale_ft + offset_ft
    return out


def encode_int16_grid(
    values_ft: np.ndarray,
    *,
    scale_ft: float = SCALE_I16_FT,
    offset_ft: float = OFFSET_FT,
    nodata: int = NODATA_I16,
) -> bytes:
    """Quantize float64 NAVD88 elevation/reach grid to little-endian int16 with NODATA."""
    out = np.full(values_ft.shape, nodata, dtype="<i2")
    valid = np.isfinite(values_ft)
    scaled = np.rint((values_ft[valid] - offset_ft) / scale_ft)
    scaled = np.clip(scaled, -32767, 32767).astype("<i2")
    out[valid] = scaled
    return out.tobytes()
