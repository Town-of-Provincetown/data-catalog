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


def _validate_subset_relpath(rel_path):
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith("/") or "\\" in rel_path:
        raise ValueError(f"Unsafe subset path: {rel_path!r}")
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"Unsafe subset path: {rel_path!r}")
    return rel_path


def _require_within(path, base, label):
    path = Path(path)
    base = Path(base)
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


def _read_checksum_map(checksums_path):
    mapping = {}
    for raw_line in checksums_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        digest_hex, rel_path = line.split("  ", 1)
        mapping[rel_path] = digest_hex
    return mapping


def _verify_run_dir(folder, dataset, run_id, *, validate_subsets):
    checksums_path = _require_within(folder / "checksums.sha256", folder, "checksums")
    manifest_path = _require_within(folder / "manifest.json", folder, "manifest")
    checked = verify_run_checksums(folder)
    manifest = read(manifest_path)
    validate_manifest(manifest)
    if manifest.get("synthetic") or manifest.get("data_kind") != "forecast":
        raise ValueError(f"Non-forecast or synthetic forecast refused for {dataset}")
    if manifest["run_id"] != run_id or manifest["dataset"] != dataset:
        raise ValueError(f"Manifest mismatch for {dataset}")
    subset_paths = [_validate_subset_relpath(info["path"]) for info in manifest["subsets"].values()]
    if len(subset_paths) != len(set(subset_paths)):
        raise ValueError(f"Duplicate subset path for {dataset}/{run_id}")
    expected_files = {"manifest.json", *subset_paths}
    if len(checked) != len(expected_files) or set(checked) != expected_files:
        raise ValueError(f"Incomplete checksum coverage for {dataset}/{run_id}")
    checksum_map = _read_checksum_map(checksums_path)
    for info in manifest["subsets"].values():
        subset_path = _require_within(folder / info["path"], folder, "subset")
        if "sha256" in info and checksum_map.get(info["path"]) != info["sha256"]:
            raise ValueError(f"Subset sha256 mismatch for {dataset}/{run_id}/{info['path']}")
        if validate_subsets:
            subset = read(subset_path)
            if subset.get("synthetic") or subset.get("data_kind") != "forecast":
                raise ValueError(f"Non-forecast or synthetic subset refused for {dataset}")
            validate_subset(subset, manifest)
    return manifest


def verify(root):
    root = Path(root)
    index_path = _require_within(root / "index.json", root, "index")
    index = read(index_path)
    validate_catalog_index(index)
    latest_dir = root / "latest"
    _require_within(latest_dir, root, "latest")
    expected = {p.stem for p in latest_dir.glob("*.json")}
    if not expected or expected != set(index["datasets"]):
        raise ValueError("Incomplete forecast snapshot")
    for dataset, entry in index["datasets"].items():
        _validate_dataset_id(dataset)
        if entry.get("synthetic") or entry.get("data_kind") != "forecast":
            raise ValueError(f"Non-forecast dataset refused in index: {dataset}")
        pointer_path = _require_within(latest_dir / f"{dataset}.json", root, "pointer")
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
        folder = _require_within(root / "runs" / dataset / run, root, "run")
        previous_runs = pointer.get("previous_runs", [])
        if not isinstance(previous_runs, list):
            raise ValueError(f"Invalid previous_runs for {dataset}")
        for past in previous_runs:
            if not isinstance(past, dict):
                raise ValueError(f"Invalid previous_runs entry for {dataset}")
            past_run = _validate_run_id(past.get("run_id"))
            past_folder = _require_within(root / "runs" / dataset / past_run, root, "previous run")
            _verify_run_dir(past_folder, dataset, past_run, validate_subsets=False)
        _verify_run_dir(folder, dataset, run, validate_subsets=True)
    return expected


def _copy_verified_file(src, src_base, dst, dst_base, label):
    src_resolved = _require_within(src, src_base, label)
    if not src_resolved.is_file():
        raise ValueError(f"Missing {label} file: {src}")
    dst_path = Path(dst)
    _require_within(dst_path, dst_base, f"staged {label}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(src_resolved.read_bytes())


def _copy_verified_forecasts(root, target, datasets):
    _copy_verified_file(root / "index.json", root, target / "index.json", target, "index")
    for dataset in sorted(datasets):
        _validate_dataset_id(dataset)
        pointer_rel = Path("latest") / f"{dataset}.json"
        _copy_verified_file(root / pointer_rel, root, target / pointer_rel, target, "pointer")
        pointer = read(_require_within(root / pointer_rel, root, "pointer"))
        runs = {
            _validate_run_id(pointer["current_run"]),
            *(_validate_run_id(item["run_id"]) for item in pointer.get("previous_runs", [])),
        }
        for run in sorted(runs):
            run_rel = Path("runs") / dataset / run
            src_run = _require_within(root / run_rel, root, "source run")
            dst_run = target / run_rel
            _require_within(dst_run, target, "staged run")
            manifest = read(_require_within(src_run / "manifest.json", src_run, "manifest"))
            _copy_verified_file(
                src_run / "checksums.sha256",
                src_run,
                dst_run / "checksums.sha256",
                dst_run,
                "checksums",
            )
            _copy_verified_file(
                src_run / "manifest.json",
                src_run,
                dst_run / "manifest.json",
                dst_run,
                "manifest",
            )
            for info in manifest["subsets"].values():
                sub_rel = _validate_subset_relpath(info["path"])
                _copy_verified_file(
                    src_run / sub_rel,
                    src_run,
                    dst_run / sub_rel,
                    dst_run,
                    "subset",
                )


def stage(data, output):
    """Package only the verified current cycles and their bounded rollback history."""
    data = Path(data)
    output = Path(output)
    root = data / "forecasts"
    if root.is_symlink():
        raise ValueError(f"Symlink refused for forecasts directory: {root}")
    datasets = verify(root)
    health_src = _require_within(data / "operational-health.json", data, "health")
    if not health_src.is_file():
        raise ValueError(f"Missing health file: {data / 'operational-health.json'}")
    health_bytes = health_src.read_bytes()
    validate_health_report(json.loads(health_bytes))
    target = output / "forecasts"
    _require_within(target, output, "staged forecasts")
    health_dst = _require_within(output / "operational-health.json", output, "staged health")
    target.mkdir(parents=True, exist_ok=True)
    _copy_verified_forecasts(root, target, datasets)
    health_dst.write_bytes(health_bytes)


def restore(source, destination):
    source = Path(source)
    destination = Path(destination)
    incoming = source / "forecasts"
    health = source / "operational-health.json"
    _require_within(destination / "forecasts", destination, "destination forecasts")
    _require_within(destination / "operational-health.json", destination, "destination health")

    # Validate all inputs before mutating destination so partial failure leaves destination untouched.
    should_copy_health = False
    health_bytes = None
    if health.is_symlink():
        raise ValueError(f"Symlink refused for health: {health}")
    if health.exists():
        health_resolved = _require_within(health, source, "health")
        if not health_resolved.is_file():
            raise ValueError(f"Missing health file: {health}")
        health_bytes = health_resolved.read_bytes()
        incoming_health = json.loads(health_bytes)
        validate_health_report(incoming_health)
        incoming_ts = parse_utc(incoming_health["generated_at"])
        health_target = destination / health.name
        if not health_target.exists():
            should_copy_health = True
        else:
            existing_health = read(health_target)
            should_copy_health = incoming_ts > parse_utc(existing_health["generated_at"])

    incoming_datasets = None
    if incoming.is_symlink():
        raise ValueError(f"Symlink refused for forecasts directory: {incoming}")
    if incoming.exists():
        incoming_datasets = verify(incoming)
        dest_index = _require_within(destination / "forecasts/index.json", destination, "destination index")
        if incoming_datasets != set(read(dest_index)["datasets"]):
            raise ValueError("Dataset list has changed. Rebuild the snapshot before publishing.")

    if incoming_datasets is None and not should_copy_health:
        return

    # Replace the directory atomically so a retired pointer cannot survive rollback.
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        tmp_path = Path(tmp)
        target_forecasts = destination / "forecasts"
        staged_forecasts = None
        if incoming_datasets is not None:
            staged_forecasts = tmp_path / "staged_forecasts"
            staged_forecasts.mkdir()
            _copy_verified_forecasts(incoming, staged_forecasts, incoming_datasets)
        swapped_forecasts = False
        if staged_forecasts is not None:
            target_forecasts.rename(tmp_path / "old")
            swapped_forecasts = True
        try:
            if staged_forecasts is not None:
                staged_forecasts.rename(target_forecasts)
            if should_copy_health:
                tmp_health = tmp_path / health.name
                tmp_health.write_bytes(health_bytes)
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
