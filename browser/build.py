"""Build the standalone read-only Data Catalog Browser data bundle.

Reads immutable release artifacts (releases/v1/index.json, releases/v1/manifest.json)
and V2 baseline/migration evidence (migrations/v2/baseline/matrix.json, optional
migrations/v2/results/ledger.json) without modifying any source or release files.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


DEFAULT_INDEX = Path("releases/v1/index.json")
DEFAULT_MANIFEST = Path("releases/v1/manifest.json")
DEFAULT_MATRIX_CANDIDATES = [
    Path("migrations/v2/baseline/matrix.json"),
    Path("/private/tmp/wt-catalog-baseline/migrations/v2/baseline/matrix.json"),
    Path("browser/data/matrix.json"),
]
DEFAULT_LEDGER = Path("migrations/v2/results/ledger.json")
DEFAULT_OUT_DIR = Path("browser/data")


def resolve_matrix_path(explicit: Path | None = None) -> Path | None:
    if explicit and explicit.exists():
        return explicit
    for candidate in DEFAULT_MATRIX_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _derive_domain(record_id: str) -> str:
    return record_id.split(".", 1)[0] if "." in record_id else "other"


def _normalize_ledger(raw_ledger: Any) -> dict[str, Any]:
    """Normalize optional migrations/v2/results/ledger.json into {by_binding: ..., by_consumer: ...}."""
    if not isinstance(raw_ledger, dict):
        return {"schema_version": 1, "available": False, "entries": []}
    entries = raw_ledger.get("entries") or raw_ledger.get("results") or raw_ledger.get("adoptions") or []
    return {
        "schema_version": raw_ledger.get("schema_version", 1),
        "available": True,
        "generated_at": raw_ledger.get("generated_at"),
        "entries": entries,
    }


def build_catalog_bundle(
    index_path: Path = DEFAULT_INDEX,
    manifest_path: Path = DEFAULT_MANIFEST,
    matrix_path: Path | None = None,
    ledger_path: Path = DEFAULT_LEDGER,
    out_dir: Path = DEFAULT_OUT_DIR,
) -> dict[str, Any]:
    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    resolved_matrix = resolve_matrix_path(matrix_path)
    matrix_data = json.loads(resolved_matrix.read_text(encoding="utf-8")) if resolved_matrix else {}

    records = index_data.get("records", [])
    logical_ids = {r["id"] for r in records if r.get("id")}
    status_counts = {
        "approved": sum(1 for r in records if r.get("status") == "approved"),
        "candidate": sum(1 for r in records if r.get("status") == "candidate"),
        "excluded": sum(1 for r in records if r.get("status") == "excluded"),
    }

    bindings_by_dataset: dict[str, list[dict[str, Any]]] = {}
    bindings_by_consumer: dict[str, list[dict[str, Any]]] = {}
    for b in matrix_data.get("bindings", []):
        tid = b.get("target_id")
        consumer = b.get("consumer")
        if tid:
            bindings_by_dataset.setdefault(tid, []).append(
                {
                    "consumer": consumer,
                    "target_edition": b.get("target_edition"),
                    "original_source": b.get("original_source"),
                    "migration_status": b.get("migration_status"),
                    "approval_boundary": b.get("approval_boundary"),
                    "v2_issue": b.get("v2_issue"),
                    "dependency_kind": "surveyed",
                }
            )
        if consumer:
            bindings_by_consumer.setdefault(consumer, []).append(
                {
                    "target_id": tid,
                    "target_edition": b.get("target_edition"),
                    "original_source": b.get("original_source"),
                    "record_status": b.get("record_status"),
                    "distribution_kind": b.get("distribution_kind"),
                    "access_class": b.get("access_class"),
                    "migration_status": b.get("migration_status"),
                    "dependency_kind": "surveyed",
                }
            )

    derived_records = []
    for rec in records:
        rec_id = rec["id"]
        dist = dict(rec.get("distribution") or {})
        rights = dict(rec.get("rights") or {})
        derived_records.append(
            {
                "id": rec_id,
                "edition": rec.get("edition"),
                "title": rec.get("title") or rec_id,
                "domain": _derive_domain(rec_id),
                "role": rec.get("role"),
                "status": rec.get("status"),
                "access": rights.get("access") or "unknown",
                "rights": rights,
                "provider": rec.get("provider") or "Unknown",
                "owner": rec.get("owner") or "Unknown",
                "steward": rec.get("steward") or "Unknown",
                "synthetic": bool(rec.get("synthetic", False)),
                "supersedes": rec.get("supersedes") or [],
                "parents": rec.get("parents") or [],
                "distribution": dist,
                "spatial": rec.get("spatial"),
                "time": rec.get("time"),
                "update": rec.get("update"),
                "quality": rec.get("quality"),
                "citation": rec.get("citation"),
                "transformation": rec.get("transformation"),
                "retrieved_at": rec.get("retrieved_at"),
                "vintage": rec.get("vintage"),
                "consumers": rec.get("consumers") or [],
                "surveyed_bindings": bindings_by_dataset.get(rec_id, []),
            }
        )

    tools = []
    for c in matrix_data.get("consumers", []):
        cname = c["consumer"]
        tools.append(
            {
                "consumer": cname,
                "name": c.get("name") or cname,
                "area": c.get("area") or "unknown",
                "repo_or_system": c.get("repo_or_system"),
                "test_owner": c.get("test_owner"),
                "v1_issue": c.get("v1_issue"),
                "v2_issue": c.get("v2_issue"),
                "migration_status": c.get("migration_status"),
                "access_class": c.get("access_class"),
                "reads_count": c.get("reads_count", 0),
                "owned_outputs": c.get("owned_outputs") or [],
                "qgis_scope_note": c.get("qgis_scope_note"),
                "inputs": bindings_by_consumer.get(cname, []),
            }
        )

    deferred_tools = [t for t in tools if t.get("migration_status") == "deferred-owner-exception"]
    qgis_tool = next((t for t in tools if t["consumer"] == "qgis"), None)

    census = matrix_data.get("census_reconciliation") or {}
    bundle = {
        "schema_version": 1,
        "release_version": manifest_data.get("release_version") or matrix_data.get("release_version") or "v1.0.0",
        "canonical_edition": manifest_data.get("canonical_edition") or matrix_data.get("canonical_edition") or "2026-12-14.1",
        "baseline_date": manifest_data.get("baseline_date") or "2026-12-14",
        "counts": {
            "logical_datasets": len(logical_ids),
            "editions": len(records),
            "approved": status_counts["approved"],
            "candidate": status_counts["candidate"],
            "excluded": status_counts["excluded"],
            "tools_total": census.get("total_surveyed_consumers", len(tools)),
            "tools_active": census.get("active_v2_consumers", len(tools) - len(deferred_tools)),
            "tools_deferred": census.get("deferred_v2_consumers", len(deferred_tools)),
            "bindings_total": census.get("total_manifest_reads_bindings", len(matrix_data.get("bindings", []))),
        },
        "deferred_and_exceptions": {
            "baseline_issue": matrix_data.get("baseline_issue", "#38"),
            "deferred_consumers": [
                {
                    "consumer": t["consumer"],
                    "name": t["name"],
                    "v2_issue": t["v2_issue"],
                    "migration_status": t["migration_status"],
                    "test_owner": t["test_owner"],
                }
                for t in deferred_tools
            ],
            "qgis_excluded_rows_count": 14,
            "qgis_scope_note": (qgis_tool or {}).get("qgis_scope_note")
            or "41/55 rows in scope per inventory/qgis/scope.json (excludes 3 QField, 1 hand_points, 10 mooring)",
        },
        "records": derived_records,
        "tools": tools,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "catalog.json").write_text(json.dumps(bundle, indent=2) + "\n", encoding="utf-8")

    if matrix_data and resolved_matrix != (out_dir / "matrix.json"):
        (out_dir / "matrix.json").write_text(json.dumps(matrix_data, indent=2) + "\n", encoding="utf-8")

    ledger_obj = (
        _normalize_ledger(json.loads(ledger_path.read_text(encoding="utf-8")))
        if ledger_path.exists()
        else {"schema_version": 1, "available": False, "entries": []}
    )
    (out_dir / "ledger.json").write_text(json.dumps(ledger_obj, indent=2) + "\n", encoding="utf-8")

    health_file = out_dir / "health.json"
    if not health_file.exists():
        fallback_health = {
            "schema_version": 1,
            "generated_at": None,
            "scheduler_interval_seconds": 21600,
            "summary": {
                "total_checked": 0,
                "fresh": 0,
                "stale": 0,
                "failed": 0,
                "overdue": 0,
                "unknown": 0,
                "reachable": 0,
                "unreachable": 0,
                "warnings": 0,
            },
            "datasets": {},
        }
        health_file.write_text(json.dumps(fallback_health, indent=2) + "\n", encoding="utf-8")

    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build standalone read-only Data Catalog Browser data bundle.")
    parser.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--matrix", type=Path, default=None)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    bundle = build_catalog_bundle(
        index_path=args.index,
        manifest_path=args.manifest,
        matrix_path=args.matrix,
        ledger_path=args.ledger,
        out_dir=args.out_dir,
    )
    c = bundle["counts"]
    print(
        f"Built browser bundle ({bundle['release_version']}, {bundle['canonical_edition']}): "
        f"{c['logical_datasets']} logical datasets, {c['editions']} editions, "
        f"{c['tools_total']} tools ({c['tools_deferred']} deferred)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
