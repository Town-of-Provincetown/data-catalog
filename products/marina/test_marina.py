import json
import math
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class MarinaCatalogTests(unittest.TestCase):
    def setUp(self):
        self.recon = load(ROOT / "products/marina/records/harbor.reconstruction/2026-12-14.1.json")
        self.layout = load(ROOT / "products/marina/records/harbor.float-layout/2026-12-14.1.json")
        self.recon_fc = load(ROOT / "products/marina/data/reconstructions_sample.geojson")
        self.layout_fc = load(ROOT / "products/marina/data/float_layout_sample.geojson")
        self.deps = load(ROOT / "inventory/marina/dependencies.json")

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["marina"]), encoding="utf-8")
            (root / "inventory/marina").mkdir(parents=True)
            (root / "inventory/marina/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")
            for rec in (self.recon, self.layout):
                dst = root / "products/marina/records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")
            for fname in ("reconstructions_sample.geojson", "float_layout_sample.geojson"):
                dst = root / "products/marina/data" / fname
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((ROOT / "products/marina/data" / fname).read_bytes())

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)

    def test_reference_point_ddm_and_chainage_seaward_direction(self):
        by_id = {f["properties"]["feature_id"]: f for f in self.layout_fc["features"]}
        # N42 02.891 W070 11.132 exact DDM conversion
        ref_pt = by_id["ref-n42-02891-w070-11132"]
        lon, lat = ref_pt["geometry"]["coordinates"]
        self.assertAlmostEqual(lat, 42.0 + 2.891 / 60.0, places=9)
        self.assertAlmostEqual(lon, -(70.0 + 11.132 / 60.0), places=9)

        # Chainage 0 ft (bulkhead corner) -> 620.75 ft (16 MacMillan edge) moves southeast (seaward)
        ch0 = by_id["ref-point-1"]
        ch620 = by_id["ref-point-2"]
        self.assertEqual(ch0["properties"]["chainage_ft"], 0.0)
        self.assertEqual(ch620["properties"]["chainage_ft"], 620.75)
        self.assertGreater(ch620["geometry"]["coordinates"][0], ch0["geometry"]["coordinates"][0])
        self.assertLess(ch620["geometry"]["coordinates"][1], ch0["geometry"]["coordinates"][1])

    def test_reconstructions_uncertainty_and_licensee_redaction(self):
        fids = {f["properties"]["feature_id"] for f in self.recon_fc["features"]}
        self.assertEqual(fids, {"marina-2008", "flyers-field-a", "flyers-field-b-2004"})
        for feat in self.layout_fc["features"]:
            self.assertNotIn("licensee", feat["properties"])
            if feat["properties"]["kind"] == "vessel area":
                self.assertEqual(feat["properties"]["depth_ft"], 130.0)
                self.assertTrue(math.isfinite(feat["properties"]["width_ft"]))


if __name__ == "__main__":
    unittest.main()
