"""Deterministic V2 verification suite for sonar (#49)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from products.sonar.v2.recipe import (
    SonarPolicyError,
    build_comparison_snapshot,
    load_pin,
    prepare_review_export,
    resolve_pinned_records,
    rollback_binding,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


class SonarV2Tests(unittest.TestCase):
    def setUp(self):
        self.sample_targets = [
            {
                "Name": "Target-SYN-001",
                "line_link_id": "swath-001",
                "Desc": "Synthetic block test",
                "UClass1": "Mooring Block",
                "UClass2": "single block - rectangle",
                "TLength": 1.2,
                "TWidth": 1.1,
                "Shadow": 0.4,
                "THeight": 0.3,
                "SurvDate": "2025-10-10",
                "ID_Date": "2025-11-18",
                "Software": "SonarWiz",
                "Latitude": 42.0,
                "Longitude": -70.0,
                "CSFFile": "synthetic.jsf",
                "SonarFile": "synthetic.jsf",
                "PingNum": 100,
                "Range": 12.0,
            }
        ]

    def test_pinned_resolution_and_access_controls(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(set(resolved.keys()), {"survey.harbor-delivery", "survey.sidescan", "survey.targets"})

        with self.assertRaises(SonarPolicyError):
            prepare_review_export(self.sample_targets, access_mode="restricted_internal")

    def test_review_export_revision_switching_and_redaction(self):
        rev0 = prepare_review_export(self.sample_targets, revision="rev0")
        rev1 = prepare_review_export(self.sample_targets, revision="rev1")
        self.assertEqual(rev0["expected_catalog_count"], 796)
        self.assertEqual(rev1["expected_catalog_count"], 828)
        row = rev1["targets"][0]
        self.assertEqual(row["target_id"], "Target-SYN-001")
        self.assertEqual(row["line_link_id"], "swath-001")
        for forbidden in ("Latitude", "Longitude", "CSFFile", "SonarFile", "PingNum", "Range"):
            self.assertNotIn(forbidden, row)

    def test_before_after_comparison_and_rollback(self):
        before = build_comparison_snapshot(revision="rev1")
        after = build_comparison_snapshot(revision="rev1")
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["crs"], "EPSG:6348")

        tx = rollback_binding()
        self.assertTrue(tx["prior_binding_preserved"])
        self.assertEqual(tx["restored_release"], "v1.0.0")
        self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_missing_and_stale_inputs_rejected(self):
        with self.assertRaises(SonarPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))
        with self.assertRaises(SonarPolicyError):
            prepare_review_export([], revision="rev1")
        with self.assertRaises(SonarPolicyError):
            resolve_pinned_records(root=Path("/nonexistent"), now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/sonar/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
