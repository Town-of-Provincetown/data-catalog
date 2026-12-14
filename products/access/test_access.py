import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class AccessCatalogTests(unittest.TestCase):
    def setUp(self):
        self.access = load(ROOT / "products/access/records/coast.access-reference/2026-12-14.1.json")
        self.landings_fc = load(ROOT / "products/access/data/town_landings_sample.geojson")
        self.deps = load(ROOT / "inventory/access/dependencies.json")

    def test_isolated_catalog_checks_with_parcels_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["access"]), encoding="utf-8")
            (root / "inventory/access").mkdir(parents=True)
            (root / "inventory/access/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            dst = root / "products/access/records/coast.access-reference/2026-12-14.1.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(self.access), encoding="utf-8")

            data_dst = root / "products/access/data/town_landings_sample.geojson"
            data_dst.parent.mkdir(parents=True, exist_ok=True)
            data_dst.write_bytes((ROOT / "products/access/data/town_landings_sample.geojson").read_bytes())

            # Stub property.parcels (#13) for isolated DAG check
            parcels_stub = {
                **self.access,
                "id": "property.parcels",
                "owner": "parcels",
                "consumers": ["parcels", "built", "access", "qgis"],
                "distribution": {"kind": "metadata", "reason": "Isolated upstream stub for property.parcels"},
                "status": "candidate",
            }
            p_dst = root / "products/parcels/records/property.parcels/2026-12-14.1.json"
            p_dst.parent.mkdir(parents=True, exist_ok=True)
            p_dst.write_text(json.dumps(parcels_stub), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)

    def test_town_landings_non_legal_notice_and_pii_exclusion(self):
        self.assertEqual(len(self.landings_fc["features"]), 14)
        self.assertIn("no geometric intersection", self.access["quality"].lower())
        self.assertIn("legal determination", self.access["quality"].lower())
        exclusions_text = " ".join(self.deps["exclusions"]).lower()
        self.assertIn("missing .prj", exclusions_text)
        self.assertIn("1127_geocoded_final.gpkg", exclusions_text)
        self.assertIn("legal determination", exclusions_text)

        forbidden = {"licensee", "issued_to", "note", "mail_address", "owner"}
        for feat in self.landings_fc["features"]:
            props = feat["properties"]
            self.assertTrue(forbidden.isdisjoint(props.keys()))
            self.assertIn("no geometric intersection constitutes a legal determination", props["legal_notice"].lower())


if __name__ == "__main__":
    unittest.main()
