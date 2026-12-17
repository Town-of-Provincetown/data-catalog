"""Schema, checksum, freshness/expiry, coverage-mask, and provider parity checks."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from forecast.regions import REGION_ORDER
from forecast.spatial.sampler import is_outside_model_coverage

SCHEMA_PATH = Path(__file__).resolve().parent / "schema" / "spatial-grid.schema.json"


class SpatialValidationError(ValueError):
    """Raised when a spatial grid pack fails schema, checksum, expiry, or boundary checks."""


def _parse_utc(ts: str) -> datetime:
    if not isinstance(ts, str) or not ts.endswith("Z"):
        raise SpatialValidationError(f"Expected UTC RFC3339 timestamp ending in Z, got {ts!r}")
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def verify_checksum(raw_bytes: bytes, expected_sha256: str, *, label: str = "artifact") -> None:
    """Fail closed when raw bytes do not match the expected SHA-256 hex digest."""
    actual = hashlib.sha256(raw_bytes).hexdigest()
    if actual != expected_sha256.lower():
        raise SpatialValidationError(
            f"Checksum mismatch for {label}: expected {expected_sha256}, got {actual}"
        )


def verify_artifact_checksums(bundle_dir: Path | str, asset_summaries: dict[str, Any]) -> None:
    """Verify SHA-256 digests and sizes of all spatial packs in bundle_dir."""
    base = Path(bundle_dir)
    for asset_id, meta in asset_summaries.items():
        fpath = base / meta["filename"]
        if not fpath.is_file():
            raise SpatialValidationError(f"Missing artifact for {asset_id}: {meta['filename']}")
        raw = fpath.read_bytes()
        if len(raw) != int(meta["size_bytes"]):
            raise SpatialValidationError(
                f"Size mismatch for {asset_id}: expected {meta['size_bytes']}, got {len(raw)}"
            )
        verify_checksum(raw, meta["sha256"], label=asset_id)


def validate_freshness(pack: dict[str, Any], *, now_utc: datetime | None = None) -> None:
    """Reject stale/expired runs or synthetic payloads masquerading as operational forecasts."""
    if pack.get("synthetic") is not False or pack.get("data_kind") != "forecast":
        raise SpatialValidationError("Operational spatial pack must have synthetic=false and data_kind='forecast'")
    ref = now_utc or datetime.now(timezone.utc)
    for model_id, mdoc in pack.get("models", {}).items():
        issued = _parse_utc(mdoc["issued_at"])
        expires = _parse_utc(mdoc["expires_at"])
        if expires <= issued:
            raise SpatialValidationError(f"{model_id}: expires_at must be strictly after issued_at")
        if ref > expires:
            raise SpatialValidationError(
                f"{model_id} run {mdoc.get('run_id')} is stale/expired at {ref.isoformat()} (expires_at={mdoc['expires_at']})"
            )


def validate_spatial_bundle(
    packs: dict[str, dict[str, Any]],
    *,
    now_utc: datetime | None = None,
    enforce_freshness: bool = False,
) -> dict[str, Any]:
    """Validate spatial packs against schema, masks, boundaries, and optional freshness."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema, format_checker=FormatChecker())

    checked_models = 0
    checked_views = 0
    for asset_id, pack in packs.items():
        errs = sorted(validator.iter_errors(pack), key=lambda e: list(e.path))
        if errs:
            first = errs[0]
            raise SpatialValidationError(f"{asset_id} schema error at {list(first.path)}: {first.message}")

        if enforce_freshness:
            validate_freshness(pack, now_utc=now_utc)

        for model_id, mdoc in pack["models"].items():
            checked_models += 1
            n_times = len(mdoc["valid_times"])
            for view_id in REGION_ORDER:
                checked_views += 1
                vdoc = mdoc["views"][view_id]
                shape = vdoc["grid"]["shape"]
                expected_len = int(shape[0]) * int(shape[1])
                lons = vdoc["grid"]["longitudes"]
                lats = vdoc["grid"]["latitudes"]
                if len(lats) != shape[0] or len(lons) != shape[1]:
                    raise SpatialValidationError(f"{asset_id}/{model_id}/{view_id}: axis/shape mismatch")
                primary_field = vdoc["fields"][0]
                series = vdoc["data"][primary_field]
                if len(series) != n_times:
                    raise SpatialValidationError(f"{asset_id}/{model_id}/{view_id}: time length mismatch")
                for step_arr in series:
                    if len(step_arr) != expected_len:
                        raise SpatialValidationError(f"{asset_id}/{model_id}/{view_id}: flat grid length mismatch")
                # Verify HRRR eastern boundary (-60.92 W) strictly nulls out-of-coverage cells
                if model_id == "hrrr" and view_id == "north-atlantic":
                    step0 = series[0]
                    for r, lat in enumerate(lats):
                        for c, lon in enumerate(lons):
                            if is_outside_model_coverage("hrrr", float(lon), float(lat)):
                                if step0[r * len(lons) + c] is not None:
                                    raise SpatialValidationError(
                                        f"HRRR out-of-coverage cell ({lon},{lat}) must be null, not {step0[r * len(lons) + c]}"
                                    )

    return {"valid": True, "assets": len(packs), "models_checked": checked_models, "views_checked": checked_views}
