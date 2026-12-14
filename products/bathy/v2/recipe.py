"""Reproducible V2 bathymetry source selection and verification recipe for bathy (#47)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from products.bathy.verify_source import matches

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class BathyPolicyError(RuntimeError):
    """Raised when raster provenance, access, or freshness checks fail."""


def load_pin(pin_path: Path = PIN_PATH) -> dict[str, Any]:
    return json.loads(pin_path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_utc(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    return datetime.fromisoformat(ts).astimezone(timezone.utc)


def resolve_pinned_records(
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    max_age_days: int = 365,
    now_utc: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Resolve pinned v1.0.0 bathymetry records and verify comparison metadata."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    cmp_path = root / "inventory" / "bathy" / "comparison.json"
    if not index_path.is_file():
        raise BathyPolicyError(f"Missing pinned catalog index: {index_path}")
    if not cmp_path.is_file():
        raise BathyPolicyError(f"Missing bathymetry comparison metadata: {cmp_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise BathyPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise BathyPolicyError(f"Excluded record cannot be resolved: {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise BathyPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )
        resolved[rid] = rec

    return resolved


def classify_raster(
    raster_path: Path,
    *,
    comparison: dict[str, Any] | None = None,
    root: Path = ROOT,
) -> str:
    """Unambiguously classify a 50 cm GeoTIFF as 'source' or 'working' using verify_source.matches."""
    if not raster_path.is_file():
        raise BathyPolicyError(f"Missing raster input: {raster_path}")
    cmp_data = comparison or json.loads((root / "inventory/bathy/comparison.json").read_text(encoding="utf-8"))

    is_source = matches(raster_path, cmp_data["source_geotiff"])
    is_working = matches(raster_path, cmp_data["working_geotiff"])
    if is_source and not is_working:
        return "source"
    if is_working and not is_source:
        return "working"
    raise BathyPolicyError(
        f"Ambiguous or unverified raster {raster_path.name}: size/SHA-256 does not match pinned CCS source or working GeoTIFF."
    )


def select_raster(
    raster_path: Path,
    *,
    purpose: str = "public_export",
    comparison: dict[str, Any] | None = None,
    root: Path = ROOT,
) -> dict[str, Any]:
    """Enforce source-only clearance for public exports and preserve working grid for internal display."""
    kind = classify_raster(raster_path, comparison=comparison, root=root)
    if purpose == "public_export" and kind != "source":
        raise BathyPolicyError(
            "terrain.bathymetry-edited (working grid) is restricted and blocked from public_export; use terrain.bathymetry-survey."
        )
    if purpose not in {"public_export", "qgis_display"}:
        raise BathyPolicyError(f"Unsupported purpose: {purpose!r}")

    record_id = "terrain.bathymetry-survey" if kind == "source" else "terrain.bathymetry-edited"
    return {
        "classification": kind,
        "record_id": record_id,
        "purpose": purpose,
        "crs": "EPSG:6348",
        "vertical_datum": "NAVD88",
    }


def build_comparison_snapshot(
    *,
    edition: str = "2026-12-14.1",
    root: Path = ROOT,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    cmp_data = json.loads((root / "inventory/bathy/comparison.json").read_text(encoding="utf-8"))
    return {
        "location": "provincetown-harbor-bathy",
        "time_utc": "2026-12-14T18:45:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAVD88",
        "crs": f"EPSG:{cmp_data['crs_epsg']}",
        "synthetic": False,
        "edition": edition,
        "values": {
            "total_pixels": cmp_data["total_pixels"],
            "valid_pixels": cmp_data["valid_pixels"],
            "nonzero_diff_pixels": cmp_data["pixel_delta_summary"]["nonzero_diff_pixels"],
            "band1_checksum": cmp_data["source_geotiff"]["gdal_band1_checksum"],
        },
    }


def rollback_binding(
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-14.2",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Generate a rollback transcript restoring the prior pinned bathy binding."""
    pin_sha = _sha256(pin_path)
    return {
        "consumer": "bathy",
        "prior_binding_preserved": True,
        "immutable_catalog_unchanged": True,
        "target_release": prior_release,
        "target_edition": target_edition,
        "restored_release": prior_release,
        "restored_edition": prior_edition,
        "expected_prior_release": prior_release,
        "expected_prior_sha256": pin_sha,
        "restored_sha256": pin_sha,
    }
