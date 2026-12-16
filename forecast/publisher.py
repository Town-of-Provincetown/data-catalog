"""Atomic staging, checksummed publishing, and verified rollback for V3 forecast runs."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .regions import REGIONS
from .validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

DEFAULT_FORECASTS_ROOT = Path("browser/data/forecasts")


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
        for pointer_file in sorted(latest_dir.glob("*.json")):
            pointer = json.loads(pointer_file.read_text(encoding="utf-8"))
            dataset_id = pointer["dataset"]
            manifest_rel = pointer["manifest_path"]
            manifest_path = forecasts_root / manifest_rel
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            validate_manifest(manifest)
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
    if manifest.get("synthetic") or manifest.get("data_kind") == "simulation":
        raise ValueError("Refusing to publish synthetic simulation into operational forecast catalog")

    dataset = manifest["dataset"]
    run_id = manifest["run_id"]
    layer = manifest["layer"]

    # Deep copy manifest so we compute exact hashes from serialized bytes
    staged_manifest = json.loads(json.dumps(manifest))
    staged_manifest["subsets"] = {}

    forecasts_root.mkdir(parents=True, exist_ok=True)
    runs_parent = forecasts_root / "runs" / dataset
    runs_parent.mkdir(parents=True, exist_ok=True)
    target_run_dir = runs_parent / run_id
    latest_dir = forecasts_root / "latest"
    latest_dir.mkdir(parents=True, exist_ok=True)
    pointer_path = latest_dir / f"{dataset}.json"

    with tempfile.TemporaryDirectory(dir=runs_parent, prefix=f".stage-{run_id}-") as tmp_dir_str:
        stage_dir = Path(tmp_dir_str)
        checksum_lines: list[str] = []

        for region, subset in sorted(subsets_by_region.items()):
            validate_subset(subset)
            for key in ("dataset", "run_id", "layer", "model", "model_id", "data_kind", "synthetic", "run_time", "valid_times"):
                if subset[key] != staged_manifest[key]:
                    raise ValueError(f"Mixed or mismatched subset {region} field {key}")

            rel_subset_path = Path(layer) / f"{region}.json"
            abs_subset_path = stage_dir / rel_subset_path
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
                checked = verify_run_checksums(target_run_dir)
                kept = json.loads((target_run_dir / "manifest.json").read_bytes())
                validate_manifest(kept)
                if kept["run_id"] != current or kept["dataset"] != dataset:
                    raise ValueError("Live forecast identity mismatch")
                expected_files = {"manifest.json", *(info["path"] for info in kept["subsets"].values())}
                if set(checked) != expected_files:
                    raise ValueError("Live forecast checksum coverage mismatch")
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
    pointer_path = forecasts_root / "latest" / f"{dataset}.json"
    if not pointer_path.is_file():
        raise ValueError(f"No published runs found for {dataset}")
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))

    if target_run_id is None:
        if not pointer.get("previous_runs"):
            raise ValueError(f"No previous run available to roll back {dataset}")
        target_run_id = pointer["previous_runs"][0]["run_id"]

    target_dir = forecasts_root / "runs" / dataset / target_run_id
    if not target_dir.is_dir():
        raise ValueError(f"Target rollback run directory missing: {target_dir}")

    checked = verify_run_checksums(target_dir)
    target_manifest = json.loads((target_dir / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(target_manifest)
    expected_files = {"manifest.json", *(info["path"] for info in target_manifest["subsets"].values())}
    if set(checked) != expected_files:
        raise ValueError("Target rollback run checksum coverage mismatch")
    for region, sub_info in target_manifest["subsets"].items():
        subset = json.loads((target_dir / sub_info["path"]).read_text(encoding="utf-8"))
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
