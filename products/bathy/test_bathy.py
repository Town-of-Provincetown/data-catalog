import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import PRIVATE, geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class BathyCatalogTests(unittest.TestCase):
    def setUp(self):
        self.delivery = load(ROOT / "products/bathy/records/survey.harbor-delivery/2026-12-14.1.json")
        self.survey = load(ROOT / "products/bathy/records/terrain.bathymetry-survey/2026-12-14.1.json")
        self.edited = load(ROOT / "products/bathy/records/terrain.bathymetry-edited/2026-12-14.1.json")
        self.deps = load(ROOT / "inventory/bathy/dependencies.json")
        self.cmp = load(ROOT / "inventory/bathy/comparison.json")

    def test_raster_comparison_and_needs_owner_input(self):
        self.assertNotEqual(
            self.cmp["source_geotiff"]["sha256"],
            self.cmp["working_geotiff"]["sha256"],
        )
        self.assertEqual(self.cmp["source_geotiff"]["internal_ifd_count"], 1)
        self.assertEqual(self.cmp["working_geotiff"]["internal_ifd_count"], 8)
        self.assertEqual(self.cmp["source_geotiff"]["gdal_band1_checksum"], 16770)
        self.assertEqual(self.cmp["working_geotiff"]["gdal_band1_checksum"], 16770)
        self.assertTrue(self.cmp["pixel_delta_summary"]["bitwise_band1_equal"])
        self.assertEqual(self.cmp["pixel_delta_summary"]["nonzero_diff_pixels"], 0)
        self.assertEqual(self.cmp["pixel_delta_summary"]["mask_diff_pixels"], 0)
        self.assertTrue(self.cmp["steward_decision"]["needs_owner_input"])
        self.assertIn("needs-owner-input", self.edited["quality"].lower())

    def test_crs_and_vertical_datum_compatibility(self):
        self.assertEqual(self.survey["spatial"]["native_crs"], "EPSG:6348")
        self.assertEqual(self.survey["spatial"]["horizontal_units"], "metre")
        self.assertEqual(self.survey["spatial"]["vertical"], self.edited["spatial"]["vertical"])
        self.assertEqual(self.survey["spatial"]["vertical"]["datum"], "NAVD88")
        self.assertEqual(self.survey["spatial"]["vertical"]["units"], "m")
        self.assertEqual(self.survey["spatial"]["vertical"]["positive"], "up")

    def test_private_regex_on_bathy_files(self):
        for area in ("products/bathy", "inventory/bathy"):
            for path in (ROOT / area).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {path}")

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["bathy"]), encoding="utf-8")
            (root / "inventory/bathy").mkdir(parents=True)
            (root / "inventory/bathy/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.delivery, self.survey, self.edited):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
