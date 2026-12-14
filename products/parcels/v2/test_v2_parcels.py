"""Deterministic V2 verification suite for parcels (#45)."""

from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from products.parcels.v2.recipe import (
    ParcelsPolicyError,
    assert_record_exportable,
    build_comparison_snapshot,
    load_pin,
    prepare_exports,
    resolve_pinned_records,
    rollback_binding,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


class ParcelsV2Tests(unittest.TestCase):
    def test_pinned_resolution_and_quarantine_enforcement(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        self.assertEqual(pin["canonical_edition"], "2026-12-14.1")
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(
            set(resolved.keys()),
            {"property.parcels", "property.assessments", "property.addresses", "property.parcel-exports"},
        )
        with self.assertRaises(ParcelsPolicyError):
            assert_record_exportable("property.structures-2025")
        with self.assertRaises(ParcelsPolicyError):
            assert_record_exportable("property.parcel-exports")

    def test_full_and_lightweight_kml_kmz_exports(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "exports"
            summary = prepare_exports(out, now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
            self.assertEqual(summary["feature_count"], 4)
            full_kml = Path(summary["artifacts"]["full_kml"])
            light_kml = Path(summary["artifacts"]["lightweight_kml"])
            full_kmz = Path(summary["artifacts"]["full_kmz"])
            light_kmz = Path(summary["artifacts"]["lightweight_kmz"])

            for p in (full_kml, light_kml, full_kmz, light_kmz):
                self.assertTrue(p.is_file())

            self.assertLess(light_kml.stat().st_size, full_kml.stat().st_size)
            root_el = ET.fromstring(light_kml.read_text(encoding="utf-8"))
            self.assertTrue(root_el.tag.endswith("kml"))
            for forbidden in ("OWNER1", "OWN_ADDR", "LS_PRICE"):
                self.assertNotIn(forbidden, full_kml.read_text(encoding="utf-8"))

            with zipfile.ZipFile(light_kmz, "r") as zf:
                self.assertIn("doc.kml", zf.namelist())
                self.assertEqual(zf.read("doc.kml"), light_kml.read_bytes())

    def test_before_after_comparison_and_rollback(self):
        before = build_comparison_snapshot(edition="2026-12-14.1")
        after = build_comparison_snapshot(edition="2026-12-14.1")
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["crs"], "EPSG:4326")

        tx = rollback_binding()
        self.assertTrue(tx["prior_binding_preserved"])
        self.assertEqual(tx["restored_release"], "v1.0.0")
        self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_missing_and_stale_inputs_rejected(self):
        with self.assertRaises(ParcelsPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))

        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "releases/v1").mkdir(parents=True)
            (fake_root / "releases/v1/index.json").write_text(
                (ROOT / "releases/v1/index.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            with self.assertRaises(ParcelsPolicyError):
                resolve_pinned_records(root=fake_root, now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/parcels/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
