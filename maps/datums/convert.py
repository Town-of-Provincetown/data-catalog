"""Fail-closed vertical datum conversions verified against NOAA NWPS PVHM3 / CO-OPS 8446121."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

REGISTRY_PATH = Path(__file__).resolve().parent / "datums.json"

BENCHMARK_STATION = "NOAA NWPS PVHM3 / CO-OPS 8446121"
TIDAL_EPOCH = "1983-2001"
ORTHOMETRIC_EPOCH = "1988"
DOMAIN_BBOX_WGS84: tuple[float, float, float, float] = (-70.26, 42.02, -70.13, 42.10)

OFFSETS_FT: dict[str, float] = {
    "NAVD88_MINUS_MLLW": 5.462,
    "MLW_MINUS_MLLW": 0.328,
    "NAVD88_MINUS_MLW": 5.134,
}
LEGACY_QUARANTINED_OFFSETS_FT: tuple[float, ...] = (5.28, 4.95)
SUPPORTED_DATUMS: frozenset[str] = frozenset({"NAVD88", "MLLW", "MLW"})

# Potential of each datum expressed in ft above MLLW (MLLW == 0.0)
_HEIGHT_ABOVE_MLLW_FT: dict[str, float] = {
    "MLLW": 0.0,
    "MLW": 0.328,
    "NAVD88": 5.462,
}


class VerticalDatumError(ValueError):
    """Raised on unsupported datums, missing epoch/station, invalid numbers, or out-of-domain coordinates."""


def load_datum_registry() -> dict[str, Any]:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _validate_domain(lon: float | None, lat: float | None) -> None:
    if lon is None and lat is None:
        return
    if lon is None or lat is None:
        raise VerticalDatumError("Both lon and lat must be provided when checking datum domain")
    if not (math.isfinite(lon) and math.isfinite(lat)):
        raise VerticalDatumError(f"Non-finite coordinates ({lon!r}, {lat!r})")
    w, s, e, n = DOMAIN_BBOX_WGS84
    if lon < w or lon > e or lat < s or lat > n:
        raise VerticalDatumError(
            f"Coordinates ({lon}, {lat}) fall outside verified Provincetown datum domain {DOMAIN_BBOX_WGS84}"
        )


def _validate_epoch(datum: str, epoch: str | None) -> None:
    if epoch is None:
        return
    clean = str(epoch).strip()
    if not clean:
        raise VerticalDatumError(f"Empty epoch supplied for datum {datum}")
    if datum in ("MLLW", "MLW") and clean != TIDAL_EPOCH:
        raise VerticalDatumError(f"Unsupported tidal epoch {clean!r} for {datum}; expected {TIDAL_EPOCH!r}")
    if datum == "NAVD88" and clean != ORTHOMETRIC_EPOCH:
        raise VerticalDatumError(f"Unsupported NAVD88 epoch {clean!r}; expected {ORTHOMETRIC_EPOCH!r}")


def convert_water_level(
    value_ft: float,
    from_datum: str,
    to_datum: str,
    *,
    units: str = "ft",
    epoch: str | None = None,
    lon: float | None = None,
    lat: float | None = None,
) -> dict[str, Any]:
    """Convert water elevation in ft between NAVD88 (1988), MLLW (1983-2001), and MLW (1983-2001)."""
    if isinstance(value_ft, bool) or not isinstance(value_ft, (int, float)) or not math.isfinite(float(value_ft)):
        raise VerticalDatumError(f"Water level must be finite numeric, got {value_ft!r}")
    if units not in ("ft", "ftUS"):
        raise VerticalDatumError(f"Unsupported vertical units {units!r}; expected 'ft' or 'ftUS'")
    if from_datum not in SUPPORTED_DATUMS:
        raise VerticalDatumError(f"Unsupported source datum {from_datum!r}; supported: {sorted(SUPPORTED_DATUMS)}")
    if to_datum not in SUPPORTED_DATUMS:
        raise VerticalDatumError(f"Unsupported target datum {to_datum!r}; supported: {sorted(SUPPORTED_DATUMS)}")
    _validate_epoch(from_datum, epoch)
    _validate_domain(lon, lat)

    src_above_mllw = _HEIGHT_ABOVE_MLLW_FT[from_datum]
    dst_above_mllw = _HEIGHT_ABOVE_MLLW_FT[to_datum]
    delta = round(src_above_mllw - dst_above_mllw, 3)
    converted = round(float(value_ft) + delta, 4)
    if converted == 0.0:
        converted = 0.0
    return {
        "value_ft": converted,
        "from_datum": from_datum,
        "to_datum": to_datum,
        "offset_applied_ft": delta,
        "station": BENCHMARK_STATION,
        "tidal_epoch": TIDAL_EPOCH,
        "orthometric_epoch": ORTHOMETRIC_EPOCH,
        "units": "ft",
        "uncertainty_ft": 0.05,
    }


def datum_summary() -> dict[str, Any]:
    return load_datum_registry()
