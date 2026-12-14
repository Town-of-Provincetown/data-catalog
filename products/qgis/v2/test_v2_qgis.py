"""Deterministic V2 verification suite for qgis (#60)."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from products.qgis.v2.recipe import (
    QgisPolicyError,
    build_comparison_snapshot,
    load_pin,
    load_scoped_layers,
    resolve_pinned_records,
    rollback_staged_qgz,
    stage_qgz_migration,
)
from scripts.catalog.checks import PRIVATE
from scripts.catalog.data import ROOT


def _build_synthetic_qgz(path: Path, layer_indices: list[int]) -> None:
    qgis_el = ET.Element("qgis")
    layers_el = ET.SubElement(qgis_el, "projectlayers")
    for idx in layer_indices:
        ml = ET.SubElement(layers_el, "maplayer", layer_index=str(idx))
        ET.SubElement(ml, "datasource").text = f"./orig/layer_{idx}.geojson"
    xml_bytes = ET.tostring(qgis_el, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("harbor_project.qgs", xml_bytes)


class QgisV2Tests(unittest.TestCase):
    def test_pinned_resolution_and_scope_partition(self):
        pin = load_pin()
        self.assertEqual(pin["release_version"], "v1.0.0")
        self.assertEqual(len(pin["reads"]), 13)
        resolved = resolve_pinned_records(now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc))
        self.assertEqual(len(resolved), 13)

        in_scope, excluded = load_scoped_layers()
        self.assertEqual(len(in_scope), 41)
        self.assertEqual(len(excluded), 14)

    def test_staged_qgz_migration_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_qgz = Path(tmp) / "harbor_orig.qgz"
            stg_qgz = Path(tmp) / "harbor_staged.qgz"
            _build_synthetic_qgz(src_qgz, [1, 3, 6, 9, 26, 54])

            res = stage_qgz_migration(
                src_qgz,
                stg_qgz,
                {1: "./v2/bathy_edited.tif"},
                now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
            )
            self.assertEqual(res["updated_in_scope_layers"], 1)
            self.assertEqual(res["untouched_excluded_layers"], 5)

            with zipfile.ZipFile(stg_qgz, "r") as zf:
                tree = ET.fromstring(zf.read("harbor_project.qgs"))
                ds_by_idx = {
                    int(ml.attrib["layer_index"]): ml.find("datasource").text
                    for ml in tree.findall(".//maplayer")
                }
            self.assertEqual(ds_by_idx[1], "./v2/bathy_edited.tif")
            for ex_idx in (3, 6, 9, 26, 54):
                self.assertEqual(ds_by_idx[ex_idx], f"./orig/layer_{ex_idx}.geojson")

            tx = rollback_staged_qgz(src_qgz, stg_qgz)
            self.assertTrue(tx["staged_qgz_removed"])
            self.assertTrue(tx["prior_binding_preserved"])
            self.assertEqual(tx["restored_sha256"], tx["expected_prior_sha256"])

    def test_excluded_layers_and_absolute_paths_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            src_qgz = Path(tmp) / "harbor_orig.qgz"
            stg_qgz = Path(tmp) / "harbor_staged.qgz"
            _build_synthetic_qgz(src_qgz, [1, 3, 54])

            for ex_idx in (3, 6, 9, 26, 54):
                with self.assertRaises(QgisPolicyError):
                    stage_qgz_migration(
                        src_qgz,
                        stg_qgz,
                        {ex_idx: "./v2/should_fail.geojson"},
                        now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
                    )

            with self.assertRaises(QgisPolicyError):
                stage_qgz_migration(
                    src_qgz,
                    stg_qgz,
                    {1: "/absolute/path/not_allowed.tif"},
                    now_utc=datetime(2026, 12, 15, tzinfo=timezone.utc),
                )

    def test_before_after_and_stale_or_missing_inputs(self):
        before = build_comparison_snapshot()
        after = build_comparison_snapshot()
        self.assertEqual(before["values"], after["values"])
        self.assertEqual(before["values"]["in_scope_rows"], 41)
        self.assertEqual(before["values"]["excluded_rows"], 14)

        with self.assertRaises(QgisPolicyError):
            resolve_pinned_records(now_utc=datetime(2028, 6, 1, tzinfo=timezone.utc))
        with self.assertRaises(QgisPolicyError):
            stage_qgz_migration(Path("/nonexistent.qgz"), Path("/tmp/x.qgz"), {})

    def test_no_private_patterns_in_v2_files(self):
        for path in (ROOT / "products/qgis/v2").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                self.assertIsNone(PRIVATE.search(path.read_text(encoding="utf-8")), f"PRIVATE match in {path}")


if __name__ == "__main__":
    unittest.main()
