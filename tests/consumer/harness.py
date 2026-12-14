"""Reusable V2 consumer verification and comparison harness.

Run from the repository root:
    python -B -m tests.consumer.harness <subcommand> [options]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.catalog.checks import PRIVATE  # noqa: E402

BASELINE_DIR = ROOT / "migrations" / "v2" / "baseline"
RELEASE_DIR = ROOT / "releases" / "v1"

FORBIDDEN_PII_FIELDS = {
    "mailing_address",
    "mail_address",
    "licensee",
    "licensee_name",
    "issued_to",
    "billing",
    "holder_name",
}

INTERNAL_PATH_RE = re.compile("/" + r"(?:private/var|tmp/v2-worktrees)/[^\s\"']+")

SERVICE_MAX_AGE_SECONDS = {
    "water.observed": 1200,
    "water.forecast": 21600,
    "water.astronomical": 864000,
    "wind.observed": 3600,
    "wind.model": 3600,
    "water.waves": 3600,
}

RESTRICTED_METADATA_ONLY_IDS = {
    "infrastructure.asset-registry",
    "operations.asset-status",
    "survey.harbor-delivery",
    "survey.sidescan",
    "survey.targets",
    "terrain.bathymetry-edited",
}


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parse_utc(ts: str) -> datetime:
    if ts.endswith("Z"):
        ts = ts[:-1] + "+00:00"
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp missing timezone: {ts}")
    return dt.astimezone(timezone.utc)


def _index_records(index_data: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(r["id"], r["edition"]): r for r in index_data["records"]}


def check_version(
    consumer_pin: dict[str, Any],
    *,
    pin_data: dict[str, Any] | None = None,
    index_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a consumer pin manifest against the V2 baseline pin and v1.0.0 index."""
    pin_data = pin_data or _load_json(BASELINE_DIR / "pin.json")
    index_data = index_data or _load_json(RELEASE_DIR / "index.json")
    records = _index_records(index_data)
    file_hashes = {
        (f["id"], f["edition"]): f["sha256"]
        for f in pin_data["fixture_references"]["file_artifacts"]
    }

    errors: list[str] = []
    warnings: list[str] = []

    if consumer_pin.get("release_version") != pin_data["release"]["version"]:
        errors.append(
            f"release_version {consumer_pin.get('release_version')!r} != pinned {pin_data['release']['version']!r}"
        )
    if consumer_pin.get("schema_version") != pin_data["release"]["catalog_schema_version"]:
        errors.append(
            f"schema_version {consumer_pin.get('schema_version')!r} != {pin_data['release']['catalog_schema_version']!r}"
        )

    consumer = consumer_pin.get("consumer")
    if consumer in {"mooring", "access"}:
        errors.append(f"consumer {consumer!r} is deferred under owner-approved exception")

    for read in consumer_pin.get("reads", []):
        rid = read.get("id")
        edition = read.get("edition")
        rec = records.get((rid, edition))
        if rec is None:
            errors.append(f"unknown catalog record {rid}@{edition}")
            continue
        if rec["status"] == "excluded":
            errors.append(f"excluded record cannot be pinned: {rid}@{edition}")
        if rid == "terrain.bathymetry-edited":
            warnings.append(
                "terrain.bathymetry-edited is a restricted display derivative; authoritative survey is terrain.bathymetry-survey"
            )
        expected_sha = file_hashes.get((rid, edition))
        if expected_sha and "sha256" in read and read["sha256"] != expected_sha:
            errors.append(
                f"sha256 mismatch for {rid}@{edition}: got {read['sha256']}, expected {expected_sha}"
            )

    return {
        "check": "version",
        "ok": not errors,
        "consumer": consumer,
        "release_version": consumer_pin.get("release_version"),
        "checked_reads": len(consumer_pin.get("reads", [])),
        "errors": errors,
        "warnings": warnings,
    }


def check_stale_feed(
    payload: dict[str, Any],
    *,
    index_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate feed freshness against the catalog record's update.max_age_seconds."""
    index_data = index_data or _load_json(RELEASE_DIR / "index.json")
    records = _index_records(index_data)

    rid = payload["record_id"]
    edition = payload.get("edition", "2026-12-14.1")
    rec = records.get((rid, edition))
    if rec is None:
        return {
            "check": "stale-feed",
            "ok": False,
            "status": "unknown-record",
            "errors": [f"Unknown record {rid}@{edition}"],
        }

    max_age = payload.get("max_age_seconds")
    if max_age is None:
        max_age = rec.get("update", {}).get("max_age_seconds")
    if max_age is None:
        max_age = SERVICE_MAX_AGE_SECONDS.get(rid)

    http_status = payload.get("http_status", 200)
    source_ts = payload.get("source_timestamp")
    checked_at = payload.get("checked_at")

    if not source_ts or not checked_at or max_age is None:
        return {
            "check": "stale-feed",
            "ok": False,
            "record_id": rid,
            "http_status": http_status,
            "status": "unknown",
            "errors": ["Missing source_timestamp, checked_at, or max_age_seconds"],
        }

    src_dt = _parse_utc(source_ts)
    chk_dt = _parse_utc(checked_at)
    age_seconds = (chk_dt - src_dt).total_seconds()

    errors: list[str] = []
    if age_seconds < -60:
        status = "future_skew"
        errors.append(f"source_timestamp is {-age_seconds:.0f}s ahead of checked_at")
    elif age_seconds > max_age:
        status = "stale"
        errors.append(
            f"HTTP {http_status} feed is stale: age {age_seconds:.0f}s > limit {max_age}s"
        )
    else:
        status = "fresh"

    return {
        "check": "stale-feed",
        "ok": not errors,
        "record_id": rid,
        "edition": edition,
        "http_status": http_status,
        "status": status,
        "age_seconds": age_seconds,
        "max_age_seconds": max_age,
        "errors": errors,
    }


def check_unavailable_input(fixture: dict[str, Any]) -> dict[str, Any]:
    """Verify consumer behavior when an upstream feed or file is unavailable or malformed."""
    errors: list[str] = []
    kind = fixture.get("fixture_kind", "unknown")
    if kind not in {"http_error", "timeout", "malformed", "empty_payload", "missing_file"}:
        errors.append(f"Unsupported unavailable-input fixture_kind: {kind!r}")
    if not fixture.get("error_surfaced"):
        errors.append("Consumer must surface an explicit error/degraded state")
    if fixture.get("silent_synthetic_fallback"):
        errors.append("Silent fallback from live/authoritative input to synthetic fixture is forbidden")
    if fixture.get("stale_or_failed_marked_live"):
        errors.append("Unavailable/failed input must never be presented as live")

    return {
        "check": "unavailable-input",
        "ok": not errors,
        "fixture_kind": kind,
        "errors": errors,
    }


def check_confidentiality(
    target_paths: list[Path],
    *,
    allow_restricted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Scan consumer artifacts or evidence files for PII, credentials, or internal paths."""
    allow_restricted_ids = allow_restricted_ids or set()
    findings: list[str] = []

    for path in target_paths:
        if path.is_dir():
            files = [p for p in sorted(path.rglob("*")) if p.is_file()]
        else:
            files = [path]

        for f in files:
            try:
                text = f.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                findings.append(f"{f}: non-UTF-8 binary payload in public-safe check")
                continue

            if PRIVATE.search(text):
                findings.append(f"{f}: matched catalog PRIVATE pattern")
            if INTERNAL_PATH_RE.search(text):
                findings.append(f"{f}: matched internal filesystem path")

            if f.suffix.lower() == ".json":
                try:
                    parsed = json.loads(text)
                    findings.extend(_scan_json_keys(f, parsed, allow_restricted_ids))
                except json.JSONDecodeError as exc:
                    findings.append(f"{f}: invalid JSON ({exc})")

    return {
        "check": "confidentiality",
        "ok": not findings,
        "scanned_targets": [str(p) for p in target_paths],
        "errors": findings,
    }


def _scan_json_keys(
    path: Path, obj: Any, allow_restricted_ids: set[str]
) -> list[str]:
    issues: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in FORBIDDEN_PII_FIELDS and v not in (None, "", []):
                issues.append(f"{path}: forbidden PII/operational field {k!r}")
            if (
                k in {"id", "record_id"}
                and isinstance(v, str)
                and v in RESTRICTED_METADATA_ONLY_IDS - allow_restricted_ids
                and "payload" in obj
            ):
                issues.append(f"{path}: restricted metadata-only record {v!r} contains payload")
            issues.extend(_scan_json_keys(path, v, allow_restricted_ids))
    elif isinstance(obj, list):
        for item in obj:
            issues.extend(_scan_json_keys(path, item, allow_restricted_ids))
    return issues


def check_offline(
    bundle_manifest: dict[str, Any],
    *,
    base_dir: Path,
    pin_data: dict[str, Any] | None = None,
    index_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate an offline bundle manifest against pinned v1.0.0 SHA-256 digests."""
    pin_data = pin_data or _load_json(BASELINE_DIR / "pin.json")
    index_data = index_data or _load_json(RELEASE_DIR / "index.json")
    records = _index_records(index_data)
    pinned_files = {
        (f["id"], f["edition"]): f["sha256"]
        for f in pin_data["fixture_references"]["file_artifacts"]
    }

    errors: list[str] = []
    if bundle_manifest.get("release_version") != pin_data["release"]["version"]:
        errors.append("Offline bundle must pin release_version v1.0.0")
    if bundle_manifest.get("runtime_urls"):
        errors.append("Offline bundle must not require unpinned runtime_urls")

    for art in bundle_manifest.get("artifacts", []):
        rid = art.get("id")
        edition = art.get("edition", "2026-12-14.1")
        rel_path = art.get("path")
        expected = pinned_files.get((rid, edition))
        if expected and art.get("sha256") != expected:
            errors.append(f"{rid}@{edition}: manifest sha256 != pinned v1.0.0 sha256")
        if rel_path:
            target = (base_dir / rel_path).resolve()
            if not target.is_file():
                errors.append(f"Missing offline artifact file: {rel_path}")
            else:
                actual = _sha256_file(target)
                if actual != art.get("sha256"):
                    errors.append(f"{rel_path}: on-disk sha256 {actual} != {art.get('sha256')}")
        rec = records.get((rid, edition))
        if rec and rec.get("synthetic") and not art.get("synthetic_labeled"):
            errors.append(f"{rid}@{edition}: synthetic fixture must set synthetic_labeled=true")

    return {
        "check": "offline",
        "ok": not errors,
        "consumer": bundle_manifest.get("consumer"),
        "checked_artifacts": len(bundle_manifest.get("artifacts", [])),
        "errors": errors,
    }


def check_rollback(transcript: dict[str, Any]) -> dict[str, Any]:
    """Validate a consumer rollback transcript restores prior pin and checksum."""
    errors: list[str] = []
    if not transcript.get("prior_binding_preserved"):
        errors.append("prior_binding_preserved must be true")
    if not transcript.get("immutable_catalog_unchanged", True):
        errors.append("immutable_catalog_unchanged must be true")
    if transcript.get("restored_release") != transcript.get("expected_prior_release"):
        errors.append("restored_release does not match expected_prior_release")
    if transcript.get("restored_sha256") != transcript.get("expected_prior_sha256"):
        errors.append("restored_sha256 does not match expected_prior_sha256")
    if transcript.get("target_release") == transcript.get("restored_release") and (
        transcript.get("target_edition") == transcript.get("restored_edition")
    ):
        errors.append("Rollback did not switch away from target_edition")

    return {
        "check": "rollback",
        "ok": not errors,
        "consumer": transcript.get("consumer"),
        "errors": errors,
    }


def compare_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    tolerance: float = 1e-6,
) -> dict[str, Any]:
    """Compare before/after consumer snapshots at the same place, time, datum, and CRS."""
    errors: list[str] = []
    for field in ("location", "time_utc", "datum", "crs", "synthetic"):
        if before.get(field) != after.get(field):
            errors.append(
                f"Metadata mismatch on {field!r}: before={before.get(field)!r} != after={after.get(field)!r}"
            )

    if before.get("time_local_tz") != after.get("time_local_tz"):
        errors.append(
            f"Timezone mismatch: {before.get('time_local_tz')!r} != {after.get('time_local_tz')!r}"
        )

    b_vals = before.get("values", {})
    a_vals = after.get("values", {})
    if set(b_vals.keys()) != set(a_vals.keys()):
        errors.append(
            f"Value keys differ: missing={sorted(set(b_vals) - set(a_vals))}, extra={sorted(set(a_vals) - set(b_vals))}"
        )
    else:
        for k in sorted(b_vals):
            bv, av = b_vals[k], a_vals[k]
            if isinstance(bv, (int, float)) and isinstance(av, (int, float)):
                if abs(bv - av) > tolerance:
                    errors.append(
                        f"Numeric delta on {k!r}: |{bv} - {av}| = {abs(bv - av)} > {tolerance}"
                    )
            elif bv != av:
                errors.append(f"Value mismatch on {k!r}: {bv!r} != {av!r}")

    return {
        "check": "compare",
        "ok": not errors,
        "tolerance": tolerance,
        "checked_keys": len(b_vals),
        "errors": errors,
    }


def format_evidence(
    *,
    consumer: str,
    v2_issue: str,
    pr_url: str,
    environment: str,
    results: list[dict[str, Any]],
    notes: str = "",
) -> str:
    """Format a sanitized Markdown evidence block for posting on a V2 issue."""
    lines = [
        f"### V2 Migration Evidence — `{consumer}` ({v2_issue})",
        "",
        f"- **Pinned Catalog Release:** `v1.0.0` (`2026-12-14.1`)",
        f"- **Consumer PR / Handoff:** {pr_url}",
        f"- **Tested Environment:** {environment}",
        "",
        "| Check | Outcome | Details |",
        "| --- | --- | --- |",
    ]
    for res in results:
        status = "PASS" if res.get("ok") else "FAIL"
        detail = "; ".join(res.get("errors", [])) or "Verified"
        lines.append(f"| `{res.get('check')}` | **{status}** | {detail} |")
    if notes:
        lines.extend(["", f"**Notes / Retained Sources:** {notes}"])
    return "\n".join(lines) + "\n"


def _cli() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("version", help="Validate consumer pin manifest")
    p_ver.add_argument("manifest", type=Path)

    p_stale = sub.add_parser("stale-feed", help="Validate feed freshness")
    p_stale.add_argument("payload", type=Path)

    p_unavail = sub.add_parser("unavailable-input", help="Validate unavailable input handling")
    p_unavail.add_argument("fixture", type=Path)

    p_conf = sub.add_parser("confidentiality", help="Scan files for PII/secrets/internal paths")
    p_conf.add_argument("paths", nargs="+", type=Path)

    p_off = sub.add_parser("offline", help="Validate offline bundle manifest")
    p_off.add_argument("manifest", type=Path)
    p_off.add_argument("--base-dir", type=Path, default=ROOT)

    p_roll = sub.add_parser("rollback", help="Validate rollback transcript")
    p_roll.add_argument("transcript", type=Path)

    p_cmp = sub.add_parser("compare", help="Compare before/after snapshots")
    p_cmp.add_argument("before", type=Path)
    p_cmp.add_argument("after", type=Path)
    p_cmp.add_argument("--tolerance", type=float, default=1e-6)

    p_ev = sub.add_parser("evidence", help="Format sanitized Markdown issue evidence")
    p_ev.add_argument("--consumer", required=True)
    p_ev.add_argument("--v2-issue", required=True)
    p_ev.add_argument("--pr-url", required=True)
    p_ev.add_argument("--environment", required=True)
    p_ev.add_argument("--results-json", type=Path, required=True)
    p_ev.add_argument("--notes", default="")

    args = parser.parse_args()
    if args.cmd == "version":
        res = check_version(_load_json(args.manifest))
    elif args.cmd == "stale-feed":
        res = check_stale_feed(_load_json(args.payload))
    elif args.cmd == "unavailable-input":
        res = check_unavailable_input(_load_json(args.fixture))
    elif args.cmd == "confidentiality":
        res = check_confidentiality(args.paths)
    elif args.cmd == "offline":
        res = check_offline(_load_json(args.manifest), base_dir=args.base_dir)
    elif args.cmd == "rollback":
        res = check_rollback(_load_json(args.transcript))
    elif args.cmd == "compare":
        res = compare_snapshots(
            _load_json(args.before), _load_json(args.after), tolerance=args.tolerance
        )
    elif args.cmd == "evidence":
        md = format_evidence(
            consumer=args.consumer,
            v2_issue=args.v2_issue,
            pr_url=args.pr_url,
            environment=args.environment,
            results=_load_json(args.results_json),
            notes=args.notes,
        )
        print(md)
        return 0
    else:
        return 2

    print(json.dumps(res, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(_cli())
