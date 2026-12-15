"""Schema and semantic integrity validation for V3 forecast manifests, subsets, and health."""

from __future__ import annotations

import functools
import hashlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from .timegrid import parse_utc

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"


@functools.lru_cache(maxsize=8)
def _load_validator(filename: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / filename).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _validate_schema(filename: str, payload: dict[str, Any], label: str) -> None:
    validator = _load_validator(filename)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        err = errors[0]
        path = ".".join(str(p) for p in err.path) or "<root>"
        raise ValueError(f"{label} failed schema validation at {path}: {err.message}")


def validate_manifest(manifest: dict[str, Any]) -> None:
    """Validate a forecast run manifest against schema and anti-mixing/completeness invariants."""
    _validate_schema("forecast-manifest.schema.json", manifest, f"manifest {manifest.get('dataset')}")

    comp = manifest["completeness"]
    if not comp["complete"]:
        raise ValueError(f"Incomplete forecast run rejected: missing steps {comp['missing_steps']}")
    if comp["mixed_runs"]:
        raise ValueError(f"Mixed forecast run rejected: run_times_found={comp['run_times_found']}")
    if len(set(comp["run_times_found"])) > 1:
        raise ValueError(f"Multiple run times found in one run: {comp['run_times_found']}")
    if comp["missing_steps"]:
        raise ValueError(f"Missing steps in complete=true manifest: {comp['missing_steps']}")

    valid_times = [parse_utc(t) for t in manifest["valid_times"]]
    if valid_times != sorted(valid_times) or len(set(valid_times)) != len(valid_times):
        raise ValueError("manifest.valid_times must be strictly increasing UTC timestamps")

    if manifest["valid_from"] != manifest["valid_times"][0] or manifest["valid_to"] != manifest["valid_times"][-1]:
        raise ValueError("manifest.valid_from/valid_to must match valid_times bounds")

    issued = parse_utc(manifest["issued_at"])
    expires = parse_utc(manifest["expires_at"])
    if expires <= issued:
        raise ValueError("manifest.expires_at must be strictly after issued_at")

    if manifest["synthetic"] and manifest["data_kind"] != "simulation":
        raise ValueError("Synthetic dataset must have data_kind='simulation'")
    if not manifest["synthetic"] and manifest["data_kind"] == "simulation":
        raise ValueError("Simulation dataset must have synthetic=true")


def validate_subset(subset: dict[str, Any], manifest: dict[str, Any] | None = None) -> None:
    """Validate a regional forecast subset against schema and optional parent manifest."""
    _validate_schema("forecast-subset.schema.json", subset, f"subset {subset.get('dataset')}/{subset.get('region')}")

    n_times = len(subset["valid_times"])
    n_lat, n_lon = subset["grid"]["shape"]
    if n_lat != len(subset["grid"]["latitudes"]) or n_lon != len(subset["grid"]["longitudes"]):
        raise ValueError("Subset grid.shape does not match latitudes/longitudes lengths")
    expected_points = n_lat * n_lon

    for field in subset["fields"]:
        if field not in subset["data"]:
            raise ValueError(f"Missing field {field} in subset.data")
        grid_series = subset["data"][field]
        if len(grid_series) != n_times:
            raise ValueError(f"Field {field} time length {len(grid_series)} != {n_times}")
        for t_idx, row in enumerate(grid_series):
            if len(row) != expected_points:
                raise ValueError(f"Field {field}[{t_idx}] point count {len(row)} != {expected_points}")

    if manifest is not None:
        for key in ("dataset", "run_id", "layer", "model", "model_id", "data_kind", "synthetic", "run_time", "valid_times"):
            if subset[key] != manifest[key]:
                raise ValueError(f"Subset {subset['region']} mismatch on {key}: {subset[key]!r} != {manifest[key]!r}")


def validate_catalog_index(index_data: dict[str, Any]) -> None:
    """Validate top-level operational forecast catalog index."""
    _validate_schema("forecast-catalog.schema.json", index_data, "forecast index.json")
    for dataset_id, entry in index_data["datasets"].items():
        if entry.get("synthetic") is True or entry.get("data_kind") == "simulation":
            raise ValueError(f"Operational datasets cannot contain synthetic simulation: {dataset_id}")


def validate_health_report(health_data: dict[str, Any]) -> None:
    """Validate operational freshness health report."""
    _validate_schema("forecast-health.schema.json", health_data, "operational-health.json")


def validate_monitoring_policy(policy_data: dict[str, Any]) -> None:
    """Validate provider monitoring policy config."""
    _validate_schema("monitoring-policy.schema.json", policy_data, "monitoring_policy.json")


def verify_run_checksums(run_dir: Path) -> list[str]:
    """Verify every SHA-256 entry in checksums.sha256 inside run_dir."""
    checksums_file = run_dir / "checksums.sha256"
    if not checksums_file.is_file():
        raise ValueError(f"Missing checksums.sha256 in {run_dir}")
    verified: list[str] = []
    for raw_line in checksums_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        expected_hash, rel_path = line.split("  ", 1)
        target = (run_dir / rel_path).resolve()
        if not target.is_relative_to(run_dir.resolve()) or not target.is_file():
            raise ValueError(f"Missing or unsafe checksummed file: {rel_path}")
        actual = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual != expected_hash:
            raise ValueError(f"SHA-256 mismatch for {rel_path}: {actual} != {expected_hash}")
        verified.append(rel_path)
    if "manifest.json" not in verified:
        raise ValueError("checksums.sha256 must cover manifest.json")
    return verified
