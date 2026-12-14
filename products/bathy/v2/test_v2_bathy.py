"""Deterministic V2 verification suite for bathy (#47)."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from products.bathy.v2.recipe import (
    BathyPolicyError,
    build_comparison_snapshot,
    classify_raster,
    load_pin,
    resolve_pinned_records,
    rollback_binding,
    select_raster,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


class BathyV2Tests(unittest.TestCase):
    def test_pinned_resolution(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(
            set(resolved.keys()),
            {"survey.harbor-delivery", "terrain.bathymetry-survey", "terrain.bathymetry-edited"},
        )

    def test_unambiguous_source_vs_working_selection_and_ambiguous_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_bytes = b"ccs-raw-50cm-source"
            wrk_bytes = b"qgis-working-overview-grid"
            amb_bytes = b"ambiguous-unverified-copy"
            cmp_stub = {
                "source_geotiff": {
                    "bytes": len(src_bytes),
                    "sha256": hashlib.sha256(src_bytes).hexdigest(),
                },
                "working_geotiff": {
                    "bytes": len(wrk_bytes),
                    "sha256": hashlib.sha256(wrk_bytes).hexdigest(),
                },
            }

            src_path = Path(tmp) / "src" / "2025_PtownH_bathy_50cm_rev0.tif"
            wrk_path = Path(tmp) / "wrk" / "2025_PtownH_bathy_50cm_rev0.tif"
            amb_path = Path(tmp) / "amb" / "2025_PtownH_bathy_50cm_rev0.tif"
            for p, data in ((src_path, src_bytes), (wrk_path, wrk_bytes), (amb_path, amb_bytes)):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)

            self.assertEqual(classify_raster(src_path, comparison=cmp_stub), "source")
            self.assertEqual(classify_raster(wrk_path, comparison=cmp_stub), "working")

            pub_ok = select_raster(src_path, purpose="public_export", comparison=cmp_stub)
            self.assertEqual(pub_ok["record_id"], "terrain.bathymetry-survey")

            # Working grid blocked for public_export, allowed for internal qgis_display
            with self.assertRaises(BathyPolicyError):
                select_raster(wrk_path, purpose="public_export", comparison=cmp_stub)
            disp_ok = select_raster(wrk_path, purpose="qgis_display", comparison=cmp_stub)
            self.assertEqual(disp_ok["record_id"], "terrain.bathymetry-edited")

            # Ambiguous raster blocked for all purposes
            with self.assertRaises(BathyPolicyError):
                classify_raster(amb_path, comparison=cmp_stub)
            with self.assertRaises(BathyPolicyError):
                select_raster(amb_path, purpose="qgis_display", comparison=cmp_stub)

    def test_before_after_comparison_and_rollback(self):
        before = build_comparison_snapshot(edition="2026-12-14.1")
        after = build_comparison_snapshot(edition="2026-12-14.1")
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["crs"], "EPSG:6348")
        self.assertEqual(before["datum"], "NAVD88")

        tx = rollback_binding()
        self.assertTrue(tx["prior_binding_preserved"])
        self.assertEqual(tx["restored_release"], "v1.0.0")
        self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_missing_and_stale_inputs_rejected(self):
        with self.assertRaises(BathyPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))
        with self.assertRaises(BathyPolicyError):
            classify_raster(Path("/nonexistent/2025_PtownH_bathy_50cm_rev0.tif"))

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/bathy/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
