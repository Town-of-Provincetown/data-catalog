"""Deterministic V2 verification suite for marina (#57)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from products.marina.v2.recipe import (
    MarinaPolicyError,
    build_comparison_snapshot,
    load_pin,
    resolve_pinned_records,
    rollback_staged_copy,
    stage_marina_copy,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


class MarinaV2Tests(unittest.TestCase):
    def test_pinned_resolution(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(set(resolved.keys()), {"harbor.reconstruction", "harbor.float-layout"})

    def test_staged_copy_preserves_crs_relative_paths_and_rollback(self):
        source_manifest = {
            "working_crs": "EPSG:2249",
            "layers": [
                {
                    "name": "reconstructions",
                    "relative_path": "data/reconstructions_sample.geojson",
                    "fields": ["feature_id", "year"],
                },
                {
                    "name": "float_layout",
                    "relative_path": "data/float_layout_sample.geojson",
                    "fields": ["feature_id", "chainage_ft"],
                },
                {
                    "name": "hand_points",
                    "relative_path": "mfe101_points.geojson",
                    "fields": ["id"],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            stage_dir = Path(tmp) / "marina_stage"
            res = stage_marina_copy(
                source_manifest,
                stage_dir,
                now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
            )
            self.assertEqual(res["staged_layer_count"], 2)
            self.assertEqual(res["skipped_ephemeral"], ["hand_points"])
            self.assertTrue((stage_dir / "data/reconstructions_sample.geojson").is_file())
            self.assertTrue((stage_dir / "data/float_layout_sample.geojson").is_file())

            tx = rollback_staged_copy(stage_dir)
            self.assertTrue(tx["staged_copy_removed"])
            self.assertTrue(tx["prior_binding_preserved"])
            self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_rejects_licensee_absolute_paths_and_wrong_crs(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(MarinaPolicyError):
                stage_marina_copy(
                    {"working_crs": "EPSG:4326", "layers": []},
                    Path(tmp) / "s1",
                    now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
                )
            with self.assertRaises(MarinaPolicyError):
                stage_marina_copy(
                    {
                        "working_crs": "EPSG:2249",
                        "layers": [{"name": "bad", "relative_path": "/abs/path.gpkg", "fields": []}],
                    },
                    Path(tmp) / "s2",
                    now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
                )
            with self.assertRaises(MarinaPolicyError):
                stage_marina_copy(
                    {
                        "working_crs": "EPSG:2249",
                        "layers": [
                            {"name": "bad_pii", "relative_path": "data/floats.gpkg", "fields": ["licensee"]}
                        ],
                    },
                    Path(tmp) / "s3",
                    now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
                )

    def test_before_after_and_stale_or_missing_inputs(self):
        before = build_comparison_snapshot()
        after = build_comparison_snapshot()
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["crs"], "EPSG:2249")

        with self.assertRaises(MarinaPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))
        with self.assertRaises(MarinaPolicyError):
            resolve_pinned_records(root=Path("/nonexistent"), now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/marina/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
