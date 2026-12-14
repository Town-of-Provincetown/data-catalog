"""Deterministic verification of the immutable V2 baseline in migrations/v2/baseline/."""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.catalog.checks import PRIVATE  # noqa: E402
from tests.consumer.harness import INTERNAL_PATH_RE  # noqa: E402

BASELINE_DIR = ROOT / "migrations" / "v2" / "baseline"
RELEASE_DIR = ROOT / "releases" / "v1"


class BaselineIntegrityTests(unittest.TestCase):
    def test_pin_matches_v1_release_and_checksums(self) -> None:
        pin = json.loads((BASELINE_DIR / "pin.json").read_text(encoding="utf-8"))
        manifest = json.loads((RELEASE_DIR / "manifest.json").read_text(encoding="utf-8"))
        index = json.loads((RELEASE_DIR / "index.json").read_text(encoding="utf-8"))
        coverage = json.loads((RELEASE_DIR / "coverage.json").read_text(encoding="utf-8"))

        self.assertEqual(pin["release"]["version"], manifest["release_version"])
        self.assertEqual(pin["release"]["canonical_edition"], manifest["canonical_edition"])
        self.assertEqual(pin["release"]["catalog_schema_version"], index["schema_version"])
        self.assertEqual(coverage["missing"], [])
        self.assertEqual(coverage["unexpected"], [])

        for asset_name, meta in pin["release"]["assets"].items():
            target = ROOT / meta["repo_path"]
            self.assertTrue(target.is_file(), f"Missing release asset: {meta['repo_path']}")
            actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            self.assertEqual(actual_sha, meta["sha256"], f"SHA mismatch on {asset_name}")

        self.assertEqual(
            len(pin["fixture_references"]["file_artifacts"]),
            len(manifest["file_artifacts"]),
        )
        self.assertEqual(pin["counts"]["v2_surveyed_consumers"], 30)
        self.assertEqual(pin["counts"]["v2_active_consumers"], 28)
        self.assertEqual(pin["counts"]["v2_deferred_consumers"], 2)
        self.assertEqual(pin["counts"]["v2_qgis_in_scope_rows"], 41)

    def test_matrix_covers_all_30_consumers_and_137_reads(self) -> None:
        matrix = json.loads((BASELINE_DIR / "matrix.json").read_text(encoding="utf-8"))
        keys = json.loads((ROOT / "inventory/coverage/keys.json").read_text(encoding="utf-8"))
        index = json.loads((RELEASE_DIR / "index.json").read_text(encoding="utf-8"))

        matrix_keys = [c["consumer"] for c in matrix["consumers"]]
        self.assertEqual(sorted(matrix_keys), sorted(keys))
        self.assertEqual(matrix["census_reconciliation"]["missed_eligible_consumers"], 0)
        self.assertEqual(len(matrix["bindings"]), 137)
        expected_reads = sum(len(d["reads"]) for d in index["dependencies"].values())
        self.assertEqual(len(matrix["bindings"]), expected_reads)

        by_key = {c["consumer"]: c for c in matrix["consumers"]}
        self.assertEqual(by_key["mooring"]["migration_status"], "deferred-owner-exception")
        self.assertEqual(by_key["access"]["migration_status"], "deferred-owner-exception")
        for k in keys:
            if k not in {"mooring", "access"}:
                self.assertEqual(by_key[k]["migration_status"], "ready-for-v2")

    def test_write_boundaries_cover_all_v2_issues_and_are_disjoint(self) -> None:
        wb = json.loads((BASELINE_DIR / "write-boundaries.json").read_text(encoding="utf-8"))
        numbers = {e["number"] for e in wb["issues"]}
        expected = set(range(38, 72)) | {113}
        self.assertEqual(numbers, expected)

        by_num = {e["number"]: e for e in wb["issues"]}
        self.assertEqual(by_num[54]["writable_paths"], [])
        self.assertEqual(by_num[59]["writable_paths"], [])
        self.assertEqual(by_num[68]["role"], "integration-owner-macmillan")
        self.assertEqual(by_num[69]["role"], "integration-owner-pierkeeper")
        self.assertEqual(by_num[70]["role"], "integration-owner-embeds")

        # Verify no two active issues claim the exact same writable path pattern.
        seen: dict[str, int] = {}
        for e in wb["issues"]:
            if e["role"] == "deferred-no-writes":
                continue
            for p in e["writable_paths"]:
                self.assertNotIn(
                    p,
                    seen,
                    f"Overlapping writable path {p!r} between #{seen.get(p)} and #{e['number']}",
                )
                seen[p] = e["number"]

    def test_baseline_checksums_and_privacy(self) -> None:
        lines = [
            line.strip()
            for line in (BASELINE_DIR / "baseline.sha256")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        self.assertEqual(len(lines), 6)
        for line in lines:
            digest, rel_path = line.split("  ", 1)
            target = ROOT / rel_path
            self.assertTrue(target.is_file(), f"Missing baseline file {rel_path}")
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
            self.assertEqual(actual, digest, f"Checksum mismatch on {rel_path}")

        for folder in (BASELINE_DIR, ROOT / "tests" / "consumer"):
            for p in sorted(folder.rglob("*")):
                if p.is_file():
                    text = p.read_text(encoding="utf-8")
                    self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {p}")
                    self.assertIsNone(INTERNAL_PATH_RE.search(text), f"Internal path in {p}")


if __name__ == "__main__":
    unittest.main()
