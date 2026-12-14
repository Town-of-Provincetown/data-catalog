import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class ChartCatalogTests(unittest.TestCase):
    def setUp(self):
        self.street = load(ROOT / "products/chart/records/basemap.street/2026-12-14.1.json")
        self.nautical = load(ROOT / "products/chart/records/basemap.nautical/2026-12-14.1.json")
        self.deps = load(ROOT / "inventory/chart/dependencies.json")

    def test_bounds_cover_provincetown_and_new_england(self):
        ptown_lon, ptown_lat = -70.185, 42.052
        for rec in (self.street, self.nautical):
            west, south, east, north = rec["spatial"]["bbox_wgs84"]
            self.assertLessEqual(west, ptown_lon)
            self.assertGreaterEqual(east, ptown_lon)
            self.assertLessEqual(south, ptown_lat)
            self.assertGreaterEqual(north, ptown_lat)
        self.assertEqual(self.nautical["spatial"]["bbox_wgs84"], [-74.0, 40.5, -66.5, 47.6])

    def test_attribution_non_navigation_and_service_terms(self):
        self.assertIn("not for navigation", self.nautical["title"].lower())
        self.assertIn("not for navigation", self.nautical["rights"]["attribution"].lower())
        self.assertIn("not for navigation", self.street["citation"].lower())
        self.assertIn("OpenStreetMap", self.street["rights"]["attribution"])
        self.assertIn("Esri", self.street["rights"]["attribution"])
        self.assertEqual(self.street["distribution"]["kind"], "service")
        self.assertEqual(self.street["rights"]["redistribution"], "prohibited")
        self.assertIn("prohibited", self.street["rights"]["cache"].lower())
        self.assertIn("z0-z19", self.street["spatial"]["resolution"])
        self.assertIn("maxzoom 19", self.street["quality"])
        self.assertIn("z0-z14", self.nautical["spatial"]["resolution"])

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["chart"]), encoding="utf-8")
            (root / "inventory/chart").mkdir(parents=True)
            (root / "inventory/chart/dependencies.json").write_text(
                json.dumps(self.deps), encoding="utf-8"
            )
            for rec in (self.street, self.nautical):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")
            # Stub upstream reads for isolated integrity verification
            for uid, owner in (("imagery.satellite", "world"), ("chart.archive", "habitat")):
                stub = {
                    **self.street,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "chart"],
                }
                dst = root / "products" / owner / "records" / uid / "2026-12-14.1.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(stub), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
