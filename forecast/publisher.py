"""Atomic staging, checksummed publishing, and verified rollback for V3 forecast runs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .regions import REGIONS
from .validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

DEFAULT_FORECASTS_ROOT = Path("browser/data/forecasts")
DATASET_RE = re.compile(r"^[a-z0-9.-]+$")


def _validate_dataset_id(dataset: Any) -> str:
    if (
        not isinstance(dataset, str)
        or not DATASET_RE.fullmatch(dataset)
        or dataset in (".", "..")
        or ".." in dataset
    ):
        raise ValueError(f"Unsafe dataset identifier: {dataset!r}")
    return dataset


def _validate_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str) or not run_id or not run_id.isascii() or not run_id.isalnum():
        raise ValueError(f"Unsafe run identifier: {run_id!r}")
    return run_id


def _validate_subset_relpath(rel_path: Any) -> str:
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        raise ValueError(f"Unsafe subset path: {rel_path!r}")
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe subset path: {rel_path!r}")
    return rel_path


def _require_within(path: Path, base: Path, label: str) -> Path:
    base_resolved = base.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(base_resolved):
        raise ValueError(f"Unsafe {label} path escapes root: {path}")
    try:
        rel = path.relative_to(base)
    except ValueError:
        raise ValueError(f"Unsafe {label} path escapes root: {path}") from None
    cur = base
    for part in rel.parts:
        if part in ("", ".", ".."):
            raise ValueError(f"Unsafe {label} path escapes root: {path}")
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Symlink refused for {label}: {cur}")
    return resolved


def _verify_checksum_hashes(
    run_dir: Path,
    manifest: dict[str, Any],
    checked: list[str],
    error_prefix: str,
) -> None:
    subset_paths = [_validate_subset_relpath(info["path"]) for info in manifest["subsets"].values()]
    if len(subset_paths) != len(set(subset_paths)):
        raise ValueError(f"{error_prefix} duplicate subset path")
    expected_files = {"manifest.json", *subset_paths}
    if len(checked) != len(expected_files) or set(checked) != expected_files:
        raise ValueError(f"{error_prefix} checksum coverage mismatch")
    checksum_map: dict[str, str] = {}
    for raw_line in (run_dir / "checksums.sha256").read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        digest_hex, rel_path = line.split("  ", 1)
        checksum_map[rel_path] = digest_hex
    for info in manifest["subsets"].values():
        _require_within(run_dir / info["path"], run_dir, "subset")
        if "sha256" in info and checksum_map.get(info["path"]) != info["sha256"]:
            raise ValueError(f"{error_prefix} subset sha256 mismatch: {info['path']}")


def _encode_json(obj: Any) -> str:
    return json.dumps(obj, indent=2, sort_keys=False, allow_nan=False) + "\n"


def _encode_compact_json(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=False, allow_nan=False) + "\n"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ensure_empty_catalog(forecasts_root: Path = DEFAULT_FORECASTS_ROOT) -> dict[str, Any]:
    """Initialize an empty operational forecast index without any synthetic data mixed in."""
    forecasts_root.mkdir(parents=True, exist_ok=True)
    index_path = forecasts_root / "index.json"
    if index_path.is_file():
        return json.loads(index_path.read_text(encoding="utf-8"))
    payload = _base_catalog_payload(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    validate_catalog_index(payload)
    index_path.write_text(_encode_json(payload), encoding="utf-8")
    return payload


def _base_catalog_payload(generated_at: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "generated_at": generated_at,
        "data_kind_policy": {
            "observations": "Station and gauge measurements only (e.g., PVHM3 observed, KPVC METAR).",
            "forecasts": "Operational numerical weather and marine model guidance (GFS, HRRR, ECMWF IFS/WAM, DWD ICON/GWAM, GFS-Wave, PVHM3 stageflow forecast).",
            "astronomical": "Deterministic harmonic tide predictions (NOAA CO-OPS 8446121).",
            "simulations": "Fictional analytical scenarios (demo.wind-field, demo.tide-surge, demo.extra-water) kept strictly separate from operational datasets.",
        },
        "regions": {k: v.to_dict() for k, v in REGIONS.items()},
        "datasets": {},
        "simulations_separate": {
            "synthetic": True,
            "records": ["demo.wind-field", "demo.tide-surge", "demo.extra-water"],
            "note": "Simulated scenarios live only under products/wind/ and tools/harbormaster-forecast/; never served in operational datasets.",
        },
    }


def _rebuild_index(forecasts_root: Path, generated_at: str | None = None) -> dict[str, Any]:
    ts = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = _base_catalog_payload(ts)
    latest_dir = forecasts_root / "latest"
    if latest_dir.is_dir():
        _require_within(latest_dir, forecasts_root, "latest")
        for pointer_file in sorted(latest_dir.glob("*.json")):
            pointer_resolved = _require_within(pointer_file, forecasts_root, "pointer")
            pointer = json.loads(pointer_resolved.read_text(encoding="utf-8"))
            dataset_id = _validate_dataset_id(pointer["dataset"])
            run_id = _validate_run_id(pointer["current_run"])
            manifest_rel = pointer["manifest_path"]
            if manifest_rel != f"runs/{dataset_id}/{run_id}/manifest.json":
                raise ValueError(f"Pointer manifest_path mismatch for {dataset_id}")
            manifest_path = _require_within(forecasts_root / manifest_rel, forecasts_root, "manifest")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            validate_manifest(manifest)
            if manifest.get("synthetic") or manifest.get("data_kind") != "forecast":
                raise ValueError(f"Refusing non-forecast or synthetic manifest for {dataset_id}")
            payload["datasets"][dataset_id] = {
                "dataset": dataset_id,
                "layer": manifest["layer"],
                "model": manifest["model"],
                "model_id": manifest["model_id"],
                "provider": manifest["provider"],
                "data_kind": manifest["data_kind"],
                "synthetic": False,
                "current_run": manifest["run_id"],
                "run_time": manifest["run_time"],
                "issued_at": manifest["issued_at"],
                "expires_at": manifest["expires_at"],
                "manifest_path": manifest_rel,
                "latest_path": f"latest/{dataset_id}.json",
                "previous_runs": pointer.get("previous_runs", []),
                "coverage_summary": {
                    reg: info["status"] for reg, info in manifest["coverage"].items()
                },
                "status": "published",
            }
    validate_catalog_index(payload)
    tmp_path = forecasts_root / ".index.json.tmp"
    tmp_path.write_text(_encode_json(payload), encoding="utf-8")
    os.replace(tmp_path, forecasts_root / "index.json")
    return payload


def publish_run(
    forecasts_root: Path,
    manifest: dict[str, Any],
    subsets_by_region: dict[str, dict[str, Any]],
    *,
    max_history: int = 5,
) -> dict[str, Any]:
    """Atomically stage, checksum, validate, and publish a forecast run, rejecting mixed/incomplete runs."""
    if manifest.get("synthetic") or manifest.get("data_kind") != "forecast":
        raise ValueError("Refusing to publish non-forecast or synthetic dataset into operational forecast catalog")

    dataset = _validate_dataset_id(manifest.get("dataset"))
    run_id = _validate_run_id(manifest.get("run_id"))
    layer = manifest.get("layer")
    if not isinstance(layer, str) or not layer or "/" in layer or "\\" in layer or layer in (".", ".."):
        raise ValueError(f"Unsafe layer identifier: {layer!r}")

    # Deep copy manifest so we compute exact hashes from serialized bytes
    staged_manifest = json.loads(json.dumps(manifest))
    staged_manifest["subsets"] = {}

    forecasts_root.mkdir(parents=True, exist_ok=True)
    runs_dir = forecasts_root / "runs"
    runs_parent = runs_dir / dataset
    target_run_dir = runs_parent / run_id
    latest_dir = forecasts_root / "latest"
    pointer_path = latest_dir / f"{dataset}.json"
    _require_within(runs_dir, forecasts_root, "runs")
    _require_within(runs_parent, forecasts_root, "dataset runs")
    _require_within(target_run_dir, runs_parent, "run")
    _require_within(latest_dir, forecasts_root, "latest")
    _require_within(pointer_path, forecasts_root, "pointer")
    runs_parent.mkdir(parents=True, exist_ok=True)
    latest_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=runs_parent, prefix=f".stage-{run_id}-") as tmp_dir_str:
        stage_dir = Path(tmp_dir_str)
        checksum_lines: list[str] = []

        for region, subset in sorted(subsets_by_region.items(), key=lambda item: str(item[0])):
            if (
                not isinstance(region, str)
                or region not in REGIONS
                or not isinstance(subset, dict)
                or subset.get("region") != region
            ):
                raise ValueError(f"Unsafe or mismatched subset region: {region!r}")
            if subset.get("synthetic") or subset.get("data_kind") != "forecast":
                raise ValueError(f"Refusing non-forecast or synthetic subset for {region}")
            validate_subset(subset)
            for key in ("dataset", "run_id", "layer", "model", "model_id", "data_kind", "synthetic", "run_time", "valid_times"):
                if subset[key] != staged_manifest[key]:
                    raise ValueError(f"Mixed or mismatched subset {region} field {key}")

            rel_subset_path = Path(layer) / f"{region}.json"
            abs_subset_path = stage_dir / rel_subset_path
            _require_within(abs_subset_path.parent, stage_dir, "subset layer")
            _require_within(abs_subset_path, stage_dir, "subset")
            abs_subset_path.parent.mkdir(parents=True, exist_ok=True)
            raw = _encode_compact_json(subset).encode("utf-8")
            abs_subset_path.write_bytes(raw)
            digest = _sha256_bytes(raw)
            checksum_lines.append(f"{digest}  {rel_subset_path.as_posix()}")
            staged_manifest["subsets"][region] = {
                "region": region,
                "path": rel_subset_path.as_posix(),
                "sha256": digest,
                "bytes": len(raw),
                "status": subset["coverage"]["status"],
            }

        validate_manifest(staged_manifest)
        for region, subset in subsets_by_region.items():
            validate_subset(subset, staged_manifest)

        manifest_raw = _encode_json(staged_manifest).encode("utf-8")
        (stage_dir / "manifest.json").write_bytes(manifest_raw)
        checksum_lines.append(f"{_sha256_bytes(manifest_raw)}  manifest.json")
        (stage_dir / "checksums.sha256").write_text("\n".join(sorted(checksum_lines)) + "\n", encoding="utf-8")

        verify_run_checksums(stage_dir)

        if pointer_path.is_file():
            current = json.loads(pointer_path.read_bytes())["current_run"]
            if current > run_id:
                raise ValueError("Older forecast refused. Use verified rollback for recovery.")
            if current == run_id:
                # Retrieval metadata may differ. Never rewrite a published cycle in place.
                resolved_target = _require_within(target_run_dir, runs_parent, "run")
                _require_within(resolved_target / "checksums.sha256", resolved_target, "checksums")
                manifest_file = _require_within(resolved_target / "manifest.json", resolved_target, "manifest")
                checked = verify_run_checksums(resolved_target)
                kept = json.loads(manifest_file.read_bytes())
                validate_manifest(kept)
                if kept.get("synthetic") or kept.get("data_kind") != "forecast":
                    raise ValueError("Refusing non-forecast or synthetic live run")
                if kept["run_id"] != current or kept["dataset"] != dataset:
                    raise ValueError("Live forecast identity mismatch")
                _verify_checksum_hashes(resolved_target, kept, checked, "Live forecast")
                return kept
        if target_run_dir.exists():
            raise ValueError("Prior cycle retained. Use verified rollback for recovery.")
        os.rename(stage_dir, target_run_dir)

    previous_runs: list[dict[str, Any]] = []
    if pointer_path.is_file():
        prev_pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
        existing_prev = [
            item for item in prev_pointer.get("previous_runs", []) if item.get("run_id") != run_id
        ]
        prev_id = prev_pointer.get("current_run")
        if prev_id and prev_id != run_id:
            previous_runs.append(
                {
                    "run_id": prev_id,
                    "manifest_path": prev_pointer["manifest_path"],
                    "retired_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        previous_runs.extend(existing_prev)
        previous_runs = previous_runs[:max_history]

    manifest_rel = f"runs/{dataset}/{run_id}/manifest.json"
    pointer_payload = {
        "schema_version": 1,
        "dataset": dataset,
        "current_run": run_id,
        "manifest_path": manifest_rel,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "previous_runs": previous_runs,
    }
    tmp_pointer = latest_dir / f".{dataset}.json.tmp"
    tmp_pointer.write_text(_encode_json(pointer_payload), encoding="utf-8")
    os.replace(tmp_pointer, pointer_path)

    _rebuild_index(forecasts_root, generated_at=staged_manifest["retrieved_at"])
    return staged_manifest


def rollback_run(
    forecasts_root: Path,
    dataset: str,
    target_run_id: str | None = None,
) -> dict[str, Any]:
    """Roll back latest pointer and index.json to a verified prior run after checksum verification."""
    dataset = _validate_dataset_id(dataset)
    if target_run_id is not None:
        target_run_id = _validate_run_id(target_run_id)

    pointer_path = forecasts_root / "latest" / f"{dataset}.json"
    pointer_resolved = _require_within(pointer_path, forecasts_root, "pointer")
    if not pointer_resolved.is_file():
        raise ValueError(f"No published runs found for {dataset}")
    pointer = json.loads(pointer_resolved.read_text(encoding="utf-8"))
    if not isinstance(pointer, dict) or pointer.get("dataset") != dataset:
        raise ValueError(f"Invalid pointer for {dataset}")
    _validate_run_id(pointer.get("current_run"))

    if target_run_id is None:
        prev_runs = pointer.get("previous_runs")
        if not isinstance(prev_runs, list) or not prev_runs or not isinstance(prev_runs[0], dict):
            raise ValueError(f"No previous run available to roll back {dataset}")
        target_run_id = _validate_run_id(prev_runs[0].get("run_id"))

    dataset_runs_dir = forecasts_root / "runs" / dataset
    _require_within(dataset_runs_dir, forecasts_root, "dataset runs")
    target_dir = dataset_runs_dir / target_run_id
    if target_dir.is_symlink():
        raise ValueError(f"Symlink refused for target rollback run: {target_dir}")
    target_resolved = _require_within(target_dir, dataset_runs_dir, "target run")
    if not target_resolved.is_dir():
        raise ValueError(f"Target rollback run directory missing: {target_dir}")

    _require_within(target_resolved / "checksums.sha256", target_resolved, "checksums")
    manifest_path = _require_within(target_resolved / "manifest.json", target_resolved, "manifest")
    checked = verify_run_checksums(target_resolved)
    target_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate_manifest(target_manifest)
    if target_manifest.get("synthetic") or target_manifest.get("data_kind") != "forecast":
        raise ValueError(f"Refusing to roll back to non-forecast or synthetic run for {dataset}")
    if target_manifest["dataset"] != dataset or target_manifest["run_id"] != target_run_id:
        raise ValueError(f"Target rollback manifest identity mismatch for {dataset}/{target_run_id}")
    _verify_checksum_hashes(target_resolved, target_manifest, checked, "Target rollback run")
    for region, sub_info in target_manifest["subsets"].items():
        subset_path = _require_within(target_resolved / sub_info["path"], target_resolved, "subset")
        subset = json.loads(subset_path.read_text(encoding="utf-8"))
        if subset.get("synthetic") or subset.get("data_kind") != "forecast":
            raise ValueError(f"Refusing non-forecast or synthetic subset for {dataset}/{region}")
        validate_subset(subset, target_manifest)

    old_current = pointer["current_run"]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    new_prev = [p for p in pointer.get("previous_runs", []) if p.get("run_id") != target_run_id]
    if old_current != target_run_id:
        new_prev.insert(
            0,
            {
                "run_id": old_current,
                "manifest_path": pointer["manifest_path"],
                "retired_at": now_iso,
            },
        )

    updated_pointer = {
        "schema_version": 1,
        "dataset": dataset,
        "current_run": target_run_id,
        "manifest_path": f"runs/{dataset}/{target_run_id}/manifest.json",
        "updated_at": now_iso,
        "rolled_back_from": old_current,
        "previous_runs": new_prev,
    }
    tmp_pointer = pointer_path.parent / f".{dataset}.json.tmp"
    tmp_pointer.write_text(_encode_json(updated_pointer), encoding="utf-8")
    os.replace(tmp_pointer, pointer_path)
    _rebuild_index(forecasts_root, generated_at=now_iso)
    return updated_pointer
