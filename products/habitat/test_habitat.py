import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import PRIVATE, geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class HabitatCatalogTests(unittest.TestCase):
    def setUp(self):
        self.habitat = load(ROOT / "products/habitat/records/coast.habitat/2026-12-14.1.json")
        self.eelgrass = load(ROOT / "products/habitat/records/coast.eelgrass-survey/2026-12-14.1.json")
        self.boundaries = load(ROOT / "products/habitat/records/boundaries.reference/2026-12-14.1.json")
        self.chart = load(ROOT / "products/habitat/records/chart.archive/2026-12-14.1.json")
        self.deps = load(ROOT / "inventory/habitat/dependencies.json")

    def test_non_navigational_chart_archive_and_eelgrass_line_distinction(self):
        self.assertIn("non-navigational", self.chart["title"].lower())
        self.assertIn("not", self.chart["transformation"].lower())
        self.assertEqual(self.chart["distribution"]["kind"], "metadata")
        self.assertEqual(self.chart["status"], "candidate")
        self.assertEqual(self.chart["spatial"]["vertical"]["positive"], "down")

        # Local CCS eelgrass survey is LineString in EPSG:6348, distinct from MassDEP polygons
        self.assertEqual(self.eelgrass["spatial"]["geometry"], "LineString")
        self.assertEqual(self.eelgrass["spatial"]["native_crs"], "EPSG:6348")
        self.assertEqual(self.eelgrass["spatial"]["horizontal_units"], "metre")
        self.assertIn("massdep", self.eelgrass["quality"].lower())

        # Reference boundaries cover Provincetown & Barnstable / CACO
        self.assertEqual(self.boundaries["spatial"]["native_crs"], "EPSG:4269")
        self.assertEqual(self.boundaries["spatial"]["working_crs"], "EPSG:26986")
        self.assertEqual(self.boundaries["spatial"]["horizontal_units"], "degree")

    def test_private_regex_on_habitat_files(self):
        for area in ("products/habitat", "inventory/habitat"):
            for path in (ROOT / area).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {path}")

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["habitat"]), encoding="utf-8")
            (root / "inventory/habitat").mkdir(parents=True)
            (root / "inventory/habitat/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.habitat, self.eelgrass, self.boundaries, self.chart):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
