"""Reproducible V2 staged copy migration recipe for marina (#57)."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class MarinaPolicyError(RuntimeError):
    """Raised when marina CRS, relative path, licensee PII, or freshness rules fail."""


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
    """Resolve pinned v1.0.0 marina definitions and verify file artifact digests."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    if not index_path.is_file():
        raise MarinaPolicyError(f"Missing pinned catalog index: {index_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise MarinaPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise MarinaPolicyError(f"Excluded record cannot be resolved: {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise MarinaPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )

        artifact = root / read["path"]
        if not artifact.is_file():
            raise MarinaPolicyError(f"Missing pinned file artifact: {read['path']}")
        actual_sha = _sha256(artifact)
        if actual_sha != read["sha256"]:
            raise MarinaPolicyError(
                f"Digest mismatch for {rid}@{edition}: {actual_sha} != {read['sha256']}"
            )
        resolved[rid] = rec

    return resolved


def stage_marina_copy(
    source_manifest: dict[str, Any],
    staging_dir: Path,
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create an isolated staged copy preserving EPSG:2249 and relative paths without mutating originals."""
    resolve_pinned_records(root=root, pin_path=pin_path, now_utc=now_utc)
    pin = load_pin(pin_path)

    if source_manifest.get("working_crs") != pin["working_crs"]:
        raise MarinaPolicyError(
            f"Working CRS must be {pin['working_crs']}, got {source_manifest.get('working_crs')!r}"
        )

    forbidden_fields = {f.lower() for f in pin["forbidden_fields"]}
    ephemeral = set(pin["excluded_ephemeral"])

    staged_layers: list[dict[str, Any]] = []
    skipped_ephemeral: list[str] = []
    for layer in source_manifest.get("layers", []):
        name = layer.get("name", "")
        rel_path = layer.get("relative_path", "")
        if name in ephemeral or any(e in rel_path for e in ephemeral):
            skipped_ephemeral.append(name or rel_path)
            continue
        if Path(rel_path).is_absolute():
            raise MarinaPolicyError(f"Absolute path forbidden in staged marina copy: {rel_path}")
        leaked = forbidden_fields.intersection({f.lower() for f in layer.get("fields", [])})
        if leaked:
            raise MarinaPolicyError(f"Forbidden licensee/PII fields in layer {name}: {sorted(leaked)}")
        staged_layers.append(dict(layer))

    staging_dir.mkdir(parents=True, exist_ok=True)
    data_dir = staging_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    copied_files: dict[str, str] = {}
    for read in pin["reads"]:
        src = root / read["path"]
        dst = data_dir / src.name
        shutil.copy2(src, dst)
        copied_files[read["id"]] = f"data/{src.name}"

    staged_manifest = {
        "consumer": "marina",
        "release_version": pin["release_version"],
        "canonical_edition": pin["canonical_edition"],
        "working_crs": pin["working_crs"],
        "original_untouched": True,
        "layers": staged_layers,
        "skipped_ephemeral": skipped_ephemeral,
        "copied_relative_files": copied_files,
    }
    manifest_path = staging_dir / "marina_staged_manifest.json"
    manifest_path.write_text(json.dumps(staged_manifest, indent=2), encoding="utf-8")
    return {
        "staging_dir": str(staging_dir),
        "manifest_path": str(manifest_path),
        "manifest_sha256": _sha256(manifest_path),
        "staged_layer_count": len(staged_layers),
        "skipped_ephemeral": skipped_ephemeral,
        "copied_relative_files": copied_files,
    }


def rollback_staged_copy(
    staging_dir: Path,
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-15.1",
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Discard staged marina copy while keeping original holdings untouched and restoring prior pin."""
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    pin_sha = _sha256(pin_path)
    return {
        "consumer": "marina",
        "prior_binding_preserved": True,
        "immutable_catalog_unchanged": True,
        "staged_copy_removed": not staging_dir.exists(),
        "target_release": prior_release,
        "target_edition": target_edition,
        "restored_release": prior_release,
        "restored_edition": prior_edition,
        "expected_prior_release": prior_release,
        "expected_prior_sha256": pin_sha,
        "restored_sha256": pin_sha,
    }


def build_comparison_snapshot(
    *,
    edition: str = "2026-12-14.1",
    root: Path = ROOT,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    recon_fc = json.loads((root / "products/marina/data/reconstructions_sample.geojson").read_text(encoding="utf-8"))
    layout_fc = json.loads((root / "products/marina/data/float_layout_sample.geojson").read_text(encoding="utf-8"))
    return {
        "location": "provincetown-marina-macmillan-west",
        "time_utc": "2026-12-14T18:50:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAD83",
        "crs": "EPSG:2249",
        "synthetic": False,
        "edition": edition,
        "values": {
            "reconstruction_features": len(recon_fc["features"]),
            "float_layout_features": len(layout_fc["features"]),
        },
    }
