"""Preserve published forecast cycles between independent Pages builds."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from .timegrid import parse_utc
from .validator import (
    validate_catalog_index,
    validate_health_report,
    validate_manifest,
    validate_subset,
    verify_run_checksums,
)

DATASET_RE = re.compile(r"[a-z0-9.-]+")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_dataset_id(dataset):
    if (
        not isinstance(dataset, str)
        or not DATASET_RE.fullmatch(dataset)
        or dataset in (".", "..")
        or ".." in dataset
    ):
        raise ValueError(f"Unsafe dataset identifier: {dataset!r}")
    return dataset


def _validate_run_id(run_id):
    if not isinstance(run_id, str) or not run_id or not run_id.isascii() or not run_id.isalnum():
        raise ValueError(f"Unsafe run identifier: {run_id!r}")
    return run_id


def _require_within(path, base, label):
    base_resolved = Path(base).resolve()
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(base_resolved):
        raise ValueError(f"Unsafe {label} path escapes root: {path}")
    return resolved


def _verify_run_dir(folder, dataset, run_id, *, validate_subsets):
    checked = verify_run_checksums(folder)
    manifest = read(folder / "manifest.json")
    validate_manifest(manifest)
    if manifest.get("synthetic") or manifest.get("data_kind") == "simulation":
        raise ValueError(f"Synthetic forecast refused for {dataset}")
    if manifest["run_id"] != run_id or manifest["dataset"] != dataset:
        raise ValueError(f"Manifest mismatch for {dataset}")
    expected_files = {"manifest.json", *(info["path"] for info in manifest["subsets"].values())}
    if set(checked) != expected_files:
        raise ValueError(f"Incomplete checksum coverage for {dataset}/{run_id}")
    if validate_subsets:
        for info in manifest["subsets"].values():
            subset_path = _require_within(folder / info["path"], folder, "subset")
            validate_subset(read(subset_path), manifest)
    return manifest


def verify(root):
    root = Path(root)
    root_resolved = root.resolve()
    index = read(root / "index.json")
    validate_catalog_index(index)
    expected = {p.stem for p in (root / "latest").glob("*.json")}
    if not expected or expected != set(index["datasets"]):
        raise ValueError("Incomplete forecast snapshot")
    for dataset, entry in index["datasets"].items():
        _validate_dataset_id(dataset)
        pointer_path = _require_within(root / "latest" / f"{dataset}.json", root_resolved, "pointer")
        pointer = read(pointer_path)
        if not isinstance(pointer, dict):
            raise ValueError(f"Invalid pointer for {dataset}")
        run = _validate_run_id(entry.get("current_run"))
        _validate_run_id(pointer.get("current_run"))
        if (
            pointer.get("current_run") != run
            or pointer.get("dataset") != dataset
            or entry.get("manifest_path") != f"runs/{dataset}/{run}/manifest.json"
            or pointer.get("manifest_path") != entry.get("manifest_path")
        ):
            raise ValueError(f"Pointer mismatch for {dataset}")
        folder = _require_within(root / "runs" / dataset / run, root_resolved, "run")
        previous_runs = pointer.get("previous_runs", [])
        if not isinstance(previous_runs, list):
            raise ValueError(f"Invalid previous_runs for {dataset}")
        for past in previous_runs:
            if not isinstance(past, dict):
                raise ValueError(f"Invalid previous_runs entry for {dataset}")
            past_run = _validate_run_id(past.get("run_id"))
            past_folder = _require_within(folder.parent / past_run, root_resolved, "previous run")
            _verify_run_dir(past_folder, dataset, past_run, validate_subsets=False)
        _verify_run_dir(folder, dataset, run, validate_subsets=True)
    return expected


def stage(data, output):
    """Package only the verified current cycles and their bounded rollback history."""
    data = Path(data)
    output = Path(output)
    root = data / "forecasts"
    datasets = verify(root)
    validate_health_report(read(data / "operational-health.json"))
    target = output / "forecasts"
    target.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()
    target_resolved = target.resolve()
    shutil.copytree(root / "latest", target / "latest")
    shutil.copyfile(root / "index.json", target / "index.json")
    for dataset in sorted(datasets):
        _validate_dataset_id(dataset)
        pointer = read(root / "latest" / f"{dataset}.json")
        runs = {
            _validate_run_id(pointer["current_run"]),
            *(_validate_run_id(item["run_id"]) for item in pointer.get("previous_runs", [])),
        }
        for run in sorted(runs):
            rel = Path("runs") / dataset / run
            src_dir = _require_within(root / rel, root_resolved, "source run")
            dst_dir = _require_within(target / rel, target_resolved, "staged run")
            shutil.copytree(src_dir, dst_dir)
    shutil.copyfile(data / "operational-health.json", output / "operational-health.json")


def restore(source, destination):
    source = Path(source)
    destination = Path(destination)
    incoming = source / "forecasts"
    health = source / "operational-health.json"

    # Validate all inputs before mutating destination so partial failure leaves destination untouched.
    should_copy_health = False
    if health.exists():
        incoming_health = read(health)
        validate_health_report(incoming_health)
        incoming_ts = parse_utc(incoming_health["generated_at"])
        health_target = destination / health.name
        if not health_target.exists():
            should_copy_health = True
        else:
            existing_health = read(health_target)
            should_copy_health = incoming_ts > parse_utc(existing_health["generated_at"])

    if incoming.exists():
        if verify(incoming) != set(read(destination / "forecasts/index.json")["datasets"]):
            raise ValueError("Dataset list has changed. Rebuild the snapshot before publishing.")

    if not incoming.exists() and not should_copy_health:
        return

    # Replace the directory atomically so a retired pointer cannot survive rollback.
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        tmp_path = Path(tmp)
        target_forecasts = destination / "forecasts"
        swapped_forecasts = False
        if incoming.exists():
            target_forecasts.rename(tmp_path / "old")
            swapped_forecasts = True
        try:
            if incoming.exists():
                shutil.copytree(incoming, target_forecasts)
            if should_copy_health:
                tmp_health = tmp_path / health.name
                shutil.copyfile(health, tmp_health)
                os.replace(tmp_health, destination / health.name)
        except Exception:
            if swapped_forecasts:
                if target_forecasts.exists():
                    shutil.rmtree(target_forecasts)
                (tmp_path / "old").rename(target_forecasts)
            raise


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2 or not sys.argv[1].strip():
        raise SystemExit("Usage: python -B -m forecast.snapshot <output_dir>")
    stage(Path("browser/data"), Path(sys.argv[1]))
