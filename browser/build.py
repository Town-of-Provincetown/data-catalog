"""Build the standalone read-only Data Catalog Browser data bundle.

Reads immutable release artifacts (releases/v1/index.json, releases/v1/manifest.json),
optional reviewed V4 catalog supplements (#140, #146), and V2 baseline/migration evidence
(migrations/v2/baseline/matrix.json, optional migrations/v2/results/ledger.json) without
modifying any source or release files.
"""

from __future__ import annotations

import argparse
import json
import re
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

PRIVATE_KEY_RE = re.compile(r"(?i)(?:station_id|^did$|^lsid$|^tx_id$|battery_status|rx_state|secret|password|token|api_key|dsn)")
PRIVATE_TEXT_RE = re.compile(
    r"(?i)(?:/Users/|/home/|/Volumes/|postgres(?:ql)?://[^\s\"']+|(https?://)[^:@\s]+:[^@\s]+@|(?:api[-_]?key|password|token)\s*[:=]\s*[^\s,;\"'&]+)"
)


def resolve_matrix_path(explicit: Path | None = None) -> Path | None:
    if explicit and explicit.exists():
        return explicit
    for candidate in DEFAULT_MATRIX_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _derive_domain(record_id: str) -> str:
    return record_id.split(".", 1)[0] if "." in record_id else "other"


def _derive_kind_label(rec: dict[str, Any]) -> str:
    meaning = ((rec.get("time") or {}).get("meaning") or "").lower()
    if rec.get("synthetic") or meaning in ("simulation", "scenario"):
        return "simulated"
    if meaning == "astronomical":
        return "predicted"
    if meaning == "forecast":
        return "forecast"
    if meaning == "derived" or rec.get("role") == "derived":
        return "derived"
    if meaning == "observation":
        return "observed"
    return "static"


def _scrub_private(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if PRIVATE_KEY_RE.search(str(k)):
                continue
            out[k] = _scrub_private(v)
        return out
    if isinstance(value, list):
        return [_scrub_private(item) for item in value]
    if isinstance(value, str):
        return PRIVATE_TEXT_RE.sub("[REDACTED]", value)
    return value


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


def _station_slug(record_id: str) -> str | None:
    for prefix in (
        "water.station-",
        "water.observed-",
        "water.history-",
        "water.summary-",
        "weather.station-",
        "weather.observed-",
        "weather.history-",
        "weather.summary-",
    ):
        if record_id.startswith(prefix):
            return record_id[len(prefix):]
    return None


def _build_observations_bundle(
    records: list[dict[str, Any]],
    *,
    supplements_meta: list[dict[str, Any]],
    obs_health: dict[str, Any] | None,
    supplement_record_ids: set[str] | None = None,
) -> dict[str, Any]:
    datum_notes = {
        "usgs_navd88": "USGS MacMillan Pier observations are reported exclusively in native feet NAVD88 (epoch 1988).",
        "noaa_mllw": "NOAA NWPS PVHM3 and CO-OPS 8446121 remain independent MLLW (1983-2001 NTDE) series.",
    }
    if not supplements_meta:
        return {
            "schema_version": 1,
            "enabled": False,
            "supplements": [],
            "datum_notes": datum_notes,
            "stations": [],
        }

    # Group V4 station records and their linked latest/history/summary editions
    grouped: dict[str, dict[str, Any]] = {}
    role_prefixes = {
        "station": ("water.station-", "weather.station-"),
        "latest": ("water.observed-", "weather.observed-"),
        "history": ("water.history-", "weather.history-"),
        "summaries": ("water.summary-", "weather.summary-"),
    }

    for rec in records:
        rid = rec.get("id", "")
        slug = _station_slug(rid)
        if not slug:
            continue
        group = grouped.setdefault(slug, {"slug": slug, "records": {}, "station_rec": None})
        role_kind = None
        for rk, prefixes in role_prefixes.items():
            if any(rid.startswith(p) for p in prefixes):
                role_kind = rk
                break
        if not role_kind:
            continue
        prev = group["records"].get(role_kind)
        # Prefer approved edition or higher edition string if multiple editions are present
        if prev is None or (rec.get("status") == "approved" and prev.get("status") != "approved") or (
            rec.get("status") == prev.get("status") and str(rec.get("edition", "")) > str(prev.get("edition", ""))
        ):
            group["records"][role_kind] = rec
            if role_kind == "station":
                group["station_rec"] = rec

    health_feeds = (obs_health or {}).get("feeds") or {}
    stations: list[dict[str, Any]] = []
    for slug in sorted(grouped.keys()):
        g = grouped[slug]
        if supplement_record_ids is not None and not any(
            r.get("id") in supplement_record_ids for r in g["records"].values()
        ):
            continue
        st_rec = g["station_rec"] or g["records"].get("latest") or g["records"].get("history")
        if not st_rec:
            continue
        spatial = st_rec.get("spatial") if isinstance(st_rec.get("spatial"), dict) else {}
        vertical = spatial.get("vertical")
        datum = vertical.get("datum") if isinstance(vertical, dict) else None
        epoch = vertical.get("epoch") if isinstance(vertical, dict) else None
        units = vertical.get("units") if isinstance(vertical, dict) else None

        rights = st_rec.get("rights") or {}
        access = rights.get("access") or "unknown"
        status = st_rec.get("status") or "candidate"
        dist = st_rec.get("distribution") or {}
        metadata_only = status != "approved" or dist.get("kind") == "metadata"
        restricted = access in ("restricted", "unknown") or status == "excluded"

        latest_rec = g["records"].get("latest")
        obs_health_entry = None
        if latest_rec and latest_rec.get("id") in health_feeds:
            obs_health_entry = _scrub_private(health_feeds[latest_rec["id"]])

        api_station = "harbor-weather" if slug == "harbor" else slug
        if metadata_only or restricted:
            api_links = {"self": None, "latest": None, "history": None, "summaries": None, "exports": None}
        else:
            path = f"/v1/environment/stations/{api_station}"
            service_url = dist.get("url") or ""
            base = service_url if service_url.endswith(path) else path
            api_links = {
                "self": base,
                "latest": f"{base}/latest" if "latest" in g["records"] else None,
                "history": f"{base}/history" if "history" in g["records"] else None,
                "summaries": f"{base}/summaries" if "summaries" in g["records"] else None,
                "exports": f"{base}/exports" if "history" in g["records"] else None,
            }

        linked = {}
        for rk in ("station", "latest", "history", "summaries"):
            r = g["records"].get(rk)
            if r:
                linked[rk] = {
                    "id": r["id"],
                    "edition": r["edition"],
                    "status": r["status"],
                    "kind_label": _derive_kind_label(r),
                    "distribution_kind": (r.get("distribution") or {}).get("kind"),
                    "max_age_seconds": (r.get("distribution") or {}).get("max_age_seconds"),
                    "cadence": (r.get("update") or {}).get("cadence"),
                }

        if datum == "NAVD88":
            datum_note = "Native ft NAVD88 — kept strictly separate from NOAA MLLW (PVHM3 / 8446121)."
        elif str(st_rec.get("id", "")).startswith("weather.") or slug == "harbor":
            datum_note = "Surface meteorological units (kn, deg_true, degF, inHg/hPa, in); kept separate from marine tidal datums."
        else:
            datum_note = f"Marine tidal datum {datum or 'unspecified'} — distinct from USGS NAVD88."

        stations.append(
            _scrub_private(
                {
                    "station": api_station,
                    "slug": slug,
                    "title": st_rec.get("title"),
                    "provider": st_rec.get("provider"),
                    "steward": st_rec.get("steward"),
                    "access": access,
                    "status": status,
                    "candidate_only": metadata_only,
                    "restricted": restricted,
                    "datum": datum,
                    "datum_epoch": epoch,
                    "native_units": units or (", ".join((rights.get("fields") or [])[:4]) if rights.get("fields") else None),
                    "datum_separation_note": datum_note,
                    "quality": st_rec.get("quality"),
                    "coverage_vintage": st_rec.get("vintage"),
                    "update_cadence": (st_rec.get("update") or {}).get("cadence"),
                    "max_age_seconds": (
                        (latest_rec or {}).get("distribution", {}).get("max_age_seconds")
                        or (1200 if "usgs" in slug else 900)
                    ),
                    "linked_records": linked,
                    "api_links": api_links,
                    "health": obs_health_entry,
                }
            )
        )

    return {
        "schema_version": 1,
        "enabled": bool(supplements_meta and stations),
        "supplements": supplements_meta,
        "datum_notes": datum_notes,
        "stations": stations,
    }


def build_catalog_bundle(
    index_path: Path = DEFAULT_INDEX,
    manifest_path: Path = DEFAULT_MANIFEST,
    matrix_path: Path | None = None,
    ledger_path: Path = DEFAULT_LEDGER,
    out_dir: Path = DEFAULT_OUT_DIR,
    supplement_paths: list[Path] | None = None,
    allow_draft_supplement: bool = False,
    observation_health_path: Path | None = None,
) -> dict[str, Any]:
    index_data = json.loads(index_path.read_text(encoding="utf-8"))
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    resolved_matrix = resolve_matrix_path(matrix_path)
    matrix_data = json.loads(resolved_matrix.read_text(encoding="utf-8")) if resolved_matrix else {}

    supplements_meta: list[dict[str, Any]] = []
    supplement_record_ids: set[str] | None = None
    if supplement_paths:
        # Pages and source health checks build the base catalog with the standard library.
        from scripts.catalog.supplement import resolve_supplements

        resolved_sup = resolve_supplements(
            list(supplement_paths),
            base_index_path=index_path,
            allow_draft=allow_draft_supplement,
        )
        records = resolved_sup.get("records", [])
        supplements_meta = resolved_sup.get("supplements", [])
        supplement_record_ids = {
            sel["id"]
            for sp in supplement_paths
            for sel in (json.loads(Path(sp).read_text(encoding="utf-8")).get("selected_records") or [])
            if sel.get("id")
        }
    else:
        records = index_data.get("records", [])

    obs_health = None
    if observation_health_path and observation_health_path.exists():
        obs_health = json.loads(observation_health_path.read_text(encoding="utf-8"))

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
            _scrub_private(
                {
                    "id": rec_id,
                    "edition": rec.get("edition"),
                    "title": rec.get("title") or rec_id,
                    "domain": _derive_domain(rec_id),
                    "role": rec.get("role"),
                    "kind_label": _derive_kind_label(rec),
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
        "supplements": supplements_meta,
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

    observations_bundle = _build_observations_bundle(
        records,
        supplements_meta=supplements_meta,
        obs_health=obs_health,
        supplement_record_ids=supplement_record_ids,
    )
    (out_dir / "observations.json").write_text(
        json.dumps(observations_bundle, indent=2) + "\n",
        encoding="utf-8",
    )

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
    parser.add_argument("--supplement", type=Path, action="append", default=[], help="Optional reviewed V4 supplement manifest")
    parser.add_argument("--allow-draft-supplement", action="store_true", help="Allow draft supplement into non-production builds")
    parser.add_argument("--observation-health", type=Path, default=None, help="Optional V4 observation health JSON report")
    args = parser.parse_args(argv)

    bundle = build_catalog_bundle(
        index_path=args.index,
        manifest_path=args.manifest,
        matrix_path=args.matrix,
        ledger_path=args.ledger,
        out_dir=args.out_dir,
        supplement_paths=args.supplement or None,
        allow_draft_supplement=args.allow_draft_supplement,
        observation_health_path=args.observation_health,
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
