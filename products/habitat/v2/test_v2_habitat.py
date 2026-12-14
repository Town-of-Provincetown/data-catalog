"""Deterministic V2 verification suite for habitat (#51)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from products.habitat.v2.recipe import (
    HabitatPolicyError,
    build_comparison_snapshot,
    load_pin,
    prepare_habitat_manifest,
    resolve_pinned_records,
    rollback_binding,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


class HabitatV2Tests(unittest.TestCase):
    def test_pinned_resolution_and_metadata_only_candidates(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(
            set(resolved.keys()),
            {"coast.habitat", "coast.eelgrass-survey", "boundaries.reference", "chart.archive"},
        )
        self.assertEqual(resolved["coast.eelgrass-survey"]["status"], "candidate")
        self.assertEqual(resolved["coast.eelgrass-survey"]["distribution"]["kind"], "metadata")
        self.assertEqual(resolved["chart.archive"]["status"], "candidate")
        self.assertEqual(resolved["chart.archive"]["distribution"]["kind"], "metadata")

    def test_non_navigational_chart_guard(self):
        manifest = prepare_habitat_manifest(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(len(manifest["layers"]), 4)
        with self.assertRaises(HabitatPolicyError):
            prepare_habitat_manifest(use_chart_for_navigation=True)

    def test_before_after_comparison_and_rollback(self):
        before = build_comparison_snapshot(edition="2026-12-14.1")
        after = build_comparison_snapshot(edition="2026-12-14.1")
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["values"]["eelgrass_geometry"], "LineString")
        self.assertEqual(before["values"]["chart_vertical_positive"], "down")

        tx = rollback_binding()
        self.assertTrue(tx["prior_binding_preserved"])
        self.assertEqual(tx["restored_release"], "v1.0.0")
        self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_missing_and_stale_inputs_rejected(self):
        with self.assertRaises(HabitatPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))
        with self.assertRaises(HabitatPolicyError):
            resolve_pinned_records(root=Path("/nonexistent"), now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/habitat/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
