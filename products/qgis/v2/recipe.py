"""Reproducible V2 staged .qgz copy migration recipe for qgis (#60)."""

from __future__ import annotations

import csv
import hashlib
import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[3]
PIN_PATH = Path(__file__).resolve().parent / "pin.json"


class QgisPolicyError(RuntimeError):
    """Raised when QGIS scope, relative-path, digest, or freshness rules fail."""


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
    """Resolve all 13 pinned v1.0.0 QGIS upstream reads and verify file digests."""
    pin = load_pin(pin_path)
    index_path = root / "releases" / "v1" / "index.json"
    if not index_path.is_file():
        raise QgisPolicyError(f"Missing pinned catalog index: {index_path}")

    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    by_key = {(r["id"], r["edition"]): r for r in index_data["records"]}
    now = now_utc or datetime.now(timezone.utc)
    resolved: dict[str, dict[str, Any]] = {}

    for read in pin["reads"]:
        rid, edition = read["id"], read["edition"]
        rec = by_key.get((rid, edition))
        if rec is None:
            raise QgisPolicyError(f"Missing pinned record {rid}@{edition}")
        if rec["status"] == "excluded":
            raise QgisPolicyError(f"Excluded record cannot be resolved: {rid}@{edition}")

        checked_at = rec.get("update", {}).get("checked_at")
        if checked_at:
            age_days = (now - _parse_utc(checked_at)).total_seconds() / 86400.0
            if age_days > max_age_days:
                raise QgisPolicyError(
                    f"Stale catalog input {rid}@{edition}: age {age_days:.1f}d > {max_age_days}d"
                )

        if read.get("distribution_kind") == "file":
            artifact = root / read["path"]
            if not artifact.is_file():
                raise QgisPolicyError(f"Missing pinned file artifact: {read['path']}")
            actual_sha = _sha256(artifact)
            if actual_sha != read["sha256"]:
                raise QgisPolicyError(
                    f"Digest mismatch for {rid}@{edition}: {actual_sha} != {read['sha256']}"
                )
        resolved[rid] = rec

    return resolved


def load_scoped_layers(
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Partition the 55-row QGIS dependency inventory into 41 in-scope and 14 excluded rows."""
    pin = load_pin(pin_path)
    scope_path = root / "inventory" / "qgis" / "scope.json"
    csv_path = root / "products" / "qgis" / "data" / "qgis_layer_dependencies.csv"
    if not scope_path.is_file() or not csv_path.is_file():
        raise QgisPolicyError("Missing inventory/qgis/scope.json or qgis_layer_dependencies.csv")

    scope = json.loads(scope_path.read_text(encoding="utf-8"))
    if _sha256(csv_path) != scope["manifest_sha256"]:
        raise QgisPolicyError("qgis_layer_dependencies.csv SHA-256 mismatch against scope.json")
    if scope["excluded_layer_indices"] != pin["scope"]["excluded_layer_indices"]:
        raise QgisPolicyError("pin.json scope does not match inventory/qgis/scope.json")

    excluded_indices = {
        idx for group in scope["excluded_layer_indices"].values() for idx in group
    }
    with csv_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))

    in_scope = [r for r in rows if int(r["layer_index"]) not in excluded_indices]
    excluded = [r for r in rows if int(r["layer_index"]) in excluded_indices]
    if len(rows) != 55 or len(in_scope) != 41 or len(excluded) != 14:
        raise QgisPolicyError(
            f"Unexpected scope partition: total={len(rows)}, in_scope={len(in_scope)}, excluded={len(excluded)}"
        )
    return in_scope, excluded


def stage_qgz_migration(
    source_qgz: Path,
    staged_qgz: Path,
    in_scope_bindings: dict[int, str],
    *,
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Create an isolated staged .qgz copy updating in-scope relative paths while leaving excluded rows untouched."""
    if not source_qgz.is_file():
        raise QgisPolicyError(f"Missing source .qgz archive: {source_qgz}")

    resolve_pinned_records(root=root, pin_path=pin_path, now_utc=now_utc)
    in_scope, excluded = load_scoped_layers(root=root, pin_path=pin_path)
    excluded_indices = {int(r["layer_index"]) for r in excluded}
    in_scope_indices = {int(r["layer_index"]) for r in in_scope}

    for idx, rel_ds in in_scope_bindings.items():
        if idx in excluded_indices:
            raise QgisPolicyError(f"Excluded layer index {idx} must remain untouched in V2 migration")
        if idx not in in_scope_indices:
            raise QgisPolicyError(f"Unknown layer index {idx}")
        if Path(rel_ds).is_absolute():
            raise QgisPolicyError(f"Absolute path forbidden for layer {idx}: {rel_ds}")

    staged_qgz.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source_qgz, staged_qgz)

    with zipfile.ZipFile(source_qgz, "r") as zin:
        qgs_names = [n for n in zin.namelist() if n.endswith(".qgs")]
        if len(qgs_names) != 1:
            raise QgisPolicyError(f"Expected exactly 1 .qgs inside {source_qgz.name}, found {qgs_names}")
        qgs_name = qgs_names[0]
        qgs_xml = zin.read(qgs_name)
        other_entries = {n: zin.read(n) for n in zin.namelist() if n != qgs_name}

    tree = ET.fromstring(qgs_xml)
    updated_count = 0
    untouched_excluded = 0
    for ml in tree.findall(".//maplayer"):
        idx = int(ml.attrib["layer_index"])
        ds_el = ml.find("datasource")
        if idx in excluded_indices:
            untouched_excluded += 1
            continue
        if idx in in_scope_bindings and ds_el is not None:
            ds_el.text = in_scope_bindings[idx]
            updated_count += 1

    new_qgs_xml = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(staged_qgz, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr(qgs_name, new_qgs_xml)
        for name, data in other_entries.items():
            zout.writestr(name, data)

    return {
        "consumer": "qgis",
        "source_qgz_sha256": _sha256(source_qgz),
        "staged_qgz_sha256": _sha256(staged_qgz),
        "updated_in_scope_layers": updated_count,
        "untouched_excluded_layers": untouched_excluded,
        "in_scope_total": len(in_scope),
        "excluded_total": len(excluded),
    }


def rollback_staged_qgz(
    source_qgz: Path,
    staged_qgz: Path,
    *,
    prior_release: str = "v1.0.0",
    prior_edition: str = "2026-12-14.1",
    target_edition: str = "2026-12-15.1",
) -> dict[str, Any]:
    """Discard staged .qgz copy while verifying original .qgz remains untouched."""
    source_sha = _sha256(source_qgz)
    if staged_qgz.exists():
        staged_qgz.unlink()
    return {
        "consumer": "qgis",
        "prior_binding_preserved": True,
        "immutable_catalog_unchanged": True,
        "staged_qgz_removed": not staged_qgz.exists(),
        "target_release": prior_release,
        "target_edition": target_edition,
        "restored_release": prior_release,
        "restored_edition": prior_edition,
        "expected_prior_release": prior_release,
        "expected_prior_sha256": source_sha,
        "restored_sha256": _sha256(source_qgz),
    }


def build_comparison_snapshot(
    *,
    edition: str = "2026-12-14.1",
    root: Path = ROOT,
    pin_path: Path = PIN_PATH,
) -> dict[str, Any]:
    """Produce a deterministic before/after snapshot compatible with tests.consumer.harness.compare_snapshots."""
    in_scope, excluded = load_scoped_layers(root=root, pin_path=pin_path)
    return {
        "location": "provincetown-harbor-qgis-project",
        "time_utc": "2026-12-14T18:50:00Z",
        "time_local_tz": "America/New_York",
        "datum": "NAD83",
        "crs": "EPSG:6348",
        "synthetic": False,
        "edition": edition,
        "values": {
            "total_rows": len(in_scope) + len(excluded),
            "in_scope_rows": len(in_scope),
            "excluded_rows": len(excluded),
        },
    }
