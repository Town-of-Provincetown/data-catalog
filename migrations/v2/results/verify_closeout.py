#!/usr/bin/env python3
"""Verify V2 migration closeout ledger, control cases, immutability, and live URLs."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
LEDGER_PATH = REPO_ROOT / "migrations" / "v2" / "results" / "ledger.json"
BASELINE_MATRIX_PATH = REPO_ROOT / "migrations" / "v2" / "baseline" / "matrix.json"
BASELINE_SHA_PATH = REPO_ROOT / "migrations" / "v2" / "baseline" / "baseline.sha256"
V1_CHECKSUMS_PATH = REPO_ROOT / "releases" / "v1" / "checksums.sha256"
QGIS_SCOPE_PATH = REPO_ROOT / "inventory" / "qgis" / "scope.json"

REQUIRED_ENTRY_FIELDS = (
    "old_binding",
    "target_id",
    "adopted_edition",
    "pr_url",
    "commit_sha",
    "tested_environment",
    "tested_date",
    "user_visible_outcome",
    "responsible_role",
    "rollback_evidence",
    "status",
)

SECRET_KEY_PATTERNS = (
    re.compile(r"(?:^|_)(?:secret|token|password|api_?key|private_key)(?:$|_)", re.IGNORECASE),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
)

LIVE_URLS = (
    "https://town-of-provincetown.github.io/tools/",
    "https://town-of-provincetown.github.io/tools/water-level/",
    "https://town-of-provincetown.github.io/tools/wind-and-tide/",
    "https://town-of-provincetown.github.io/tools/lex-lean/",
    "https://town-of-provincetown.github.io/macmillan/",
    "https://town-of-provincetown.github.io/data-catalog/",
)


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _verify_sha256_file(checksum_file: Path, root: Path) -> int:
    count = 0
    for raw_line in checksum_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        expected_hash, rel_path = line.split(None, 1)
        rel_path = rel_path.lstrip("*")
        target = root / rel_path
        if not target.is_file():
            raise AssertionError(f"Missing checksummed file: {target}")
        actual_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual_hash != expected_hash:
            raise AssertionError(f"Checksum mismatch for {rel_path}: {actual_hash} != {expected_hash}")
        count += 1
    return count


def _scan_for_secrets(obj: object, location: str) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "checked_patterns":
                continue
            if SECRET_KEY_PATTERNS[0].search(str(key)):
                raise AssertionError(f"Suspicious secret-like key {key!r} at {location}")
            _scan_for_secrets(value, f"{location}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_for_secrets(item, f"{location}[{idx}]")
    elif isinstance(obj, str):
        for pattern in SECRET_KEY_PATTERNS[1:]:
            if pattern.search(obj):
                raise AssertionError(f"Suspicious token literal at {location}")


def verify_ledger_coverage(ledger: dict, matrix: dict) -> None:
    """Verify 30/30 surveyed consumers and 137/137 reads bindings are reconciled."""
    expected_consumers = [c["consumer"] for c in matrix["consumers"]]
    ledger_consumers = [c["consumer"] for c in ledger["consumers"]]
    if len(ledger_consumers) != 30 or set(ledger_consumers) != set(expected_consumers):
        raise AssertionError(
            f"Consumer mismatch: expected {len(expected_consumers)} ({sorted(expected_consumers)}), "
            f"got {len(ledger_consumers)} ({sorted(ledger_consumers)})"
        )

    for entry in ledger["consumers"]:
        for field in REQUIRED_ENTRY_FIELDS:
            if field not in entry or entry[field] in (None, ""):
                raise AssertionError(f"Consumer {entry.get('consumer')} missing field {field!r}")
        if entry["status"] not in ("verified-adopted", "excluded-owner-exception"):
            raise AssertionError(f"Invalid consumer status {entry['status']!r} for {entry['consumer']}")
        if entry["status"] == "verified-adopted" and entry["adopted_edition"] != "2026-12-14.1":
            raise AssertionError(f"Adopted consumer {entry['consumer']} has unexpected edition {entry['adopted_edition']}")
        if entry["status"] == "excluded-owner-exception" and entry["adopted_edition"] != "excluded-owner-exception":
            raise AssertionError(f"Excluded consumer {entry['consumer']} has unexpected edition {entry['adopted_edition']}")

    expected_edges = [(b["consumer"], b["target_id"], b["original_source"]) for b in matrix["bindings"]]
    ledger_edges = [(r["consumer"], r["target_id"], r["old_binding"]) for r in ledger["reads"]]
    if len(ledger_edges) != 137 or ledger_edges != expected_edges:
        raise AssertionError(
            f"Reads binding mismatch: expected {len(expected_edges)} edges, got {len(ledger_edges)}"
        )

    for read_entry in ledger["reads"]:
        for field in REQUIRED_ENTRY_FIELDS:
            if field not in read_entry or read_entry[field] in (None, ""):
                raise AssertionError(
                    f"Read {read_entry.get('consumer')}->{read_entry.get('target_id')} missing field {field!r}"
                )

    summary = ledger["summary"]
    if summary["total_surveyed_consumers"] != 30 or summary["total_manifest_reads_bindings"] != 137:
        raise AssertionError(f"Unexpected ledger summary counts: {summary}")
    if summary["verified_adopted_consumers"] + summary["excluded_owner_exception_consumers"] != 30:
        raise AssertionError(f"Consumer summary does not sum to 30: {summary}")
    if summary["verified_adopted_reads"] + summary["excluded_owner_exception_reads"] != 137:
        raise AssertionError(f"Reads summary does not sum to 137: {summary}")


def verify_control_cases(ledger: dict) -> None:
    """Verify cross-tool control cases and QGIS scope exclusions."""
    cases = ledger["cross_tool_control_cases"]

    pvhm3 = cases["pvhm3_station_timestamp_consistency"]
    if pvhm3["status"] != "passed" or pvhm3["nwps_lid"] != "PVHM3" or pvhm3["coops_station_id"] != "8446121":
        raise AssertionError(f"PVHM3 control case invalid: {pvhm3}")
    if set(pvhm3["shared_records"]) != {"water.observed", "water.forecast", "water.astronomical", "water.station-pvhm3"}:
        raise AssertionError(f"PVHM3 shared records mismatch: {pvhm3['shared_records']}")

    grid = cases["building_road_reach_grid_alignment"]
    if grid["status"] != "passed" or grid["spatial_grid"]["crs"] != "EPSG:2249":
        raise AssertionError(f"Grid alignment control case invalid: {grid}")
    for required_id in ("property.buildings", "infrastructure.roads", "flood.reach"):
        if required_id not in grid["shared_records"]:
            raise AssertionError(f"Missing {required_id} in grid alignment control case")

    synth = cases["synthetic_vs_live_separation"]
    if synth["status"] != "passed":
        raise AssertionError(f"Synthetic separation control case failed: {synth}")
    flags = synth["synthetic_flags"]
    if not flags["tools_wind_and_tide"]["synthetic"] or flags["tools_wind_and_tide"]["live_weather_active"]:
        raise AssertionError("wind-and-tide must remain synthetic and not silently live")
    if not flags["design_system"]["synthetic"] or flags["design_system"]["is_official_requirement"]:
        raise AssertionError("design-system must remain synthetic and non-official")
    if not flags["macmillan_scenarios"]["synthetic"] or flags["macmillan_live_water"]["synthetic"]:
        raise AssertionError("macmillan synthetic/live separation violated")

    scope = _load_json(QGIS_SCOPE_PATH)
    excluded = scope["excluded_layer_indices"]
    excluded_count = sum(len(v) for v in excluded.values())
    if excluded_count != 14:
        raise AssertionError(f"Expected 14 excluded QGIS layers in scope.json, got {excluded_count}")


def verify_no_secrets(ledger: dict) -> None:
    """Verify zero secrets appear in public pins, manifests, and closeout ledger."""
    _scan_for_secrets(ledger, "ledger.json")
    for pin_path in sorted(REPO_ROOT.glob("products/*/v2/pin.json")):
        _scan_for_secrets(_load_json(pin_path), str(pin_path.relative_to(REPO_ROOT)))
    _scan_for_secrets(_load_json(REPO_ROOT / "releases" / "v1" / "manifest.json"), "releases/v1/manifest.json")


def verify_live_urls() -> list[tuple[str, int]]:
    """Verify all 5 live GitHub Pages deployment URLs return HTTP 200."""
    results = []
    for url in LIVE_URLS:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "ptown-catalog-closeout/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                code = resp.getcode()
        except urllib.error.HTTPError as err:
            code = err.code
        if code != 200:
            raise AssertionError(f"Live URL {url} returned HTTP {code} (expected 200)")
        results.append((url, code))
    return results


def verify_closeout(live: bool = False) -> dict:
    """Run all V2 closeout checks and return a structured summary."""
    ledger = _load_json(LEDGER_PATH)
    matrix = _load_json(BASELINE_MATRIX_PATH)

    verify_ledger_coverage(ledger, matrix)
    verify_control_cases(ledger)
    verify_no_secrets(ledger)

    v1_count = _verify_sha256_file(V1_CHECKSUMS_PATH, REPO_ROOT)
    baseline_count = _verify_sha256_file(BASELINE_SHA_PATH, REPO_ROOT)

    live_results = verify_live_urls() if live else []
    return {
        "consumers_verified": len(ledger["consumers"]),
        "reads_verified": len(ledger["reads"]),
        "v1_checksums_verified": v1_count,
        "baseline_checksums_verified": baseline_count,
        "live_urls_verified": live_results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify V2 migration closeout.")
    parser.add_argument("--live", action="store_true", help="Also verify live deployment URLs return HTTP 200.")
    args = parser.parse_args(argv)
    summary = verify_closeout(live=args.live)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
