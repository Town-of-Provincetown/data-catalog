import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class TownsCatalogTests(unittest.TestCase):
    def setUp(self):
        self.boundaries = load(ROOT / "products/towns/records/boundaries.municipal/2026-12-14.1.json")
        self.facts = load(ROOT / "products/towns/records/municipality.public-facts/2026-12-14.1.json")
        self.sample = load(ROOT / "products/towns/data/public-facts-sample.json")
        self.deps = load(ROOT / "inventory/towns/dependencies.json")

    def test_provincetown_second_town_and_ambiguous_name_lookup(self):
        by_geoid = {row["geoid"]: row for row in self.sample}

        # Provincetown (active customer Authority)
        ptown = by_geoid["2500155500"]
        self.assertEqual((ptown["name"], ptown["state"], ptown["suggested_slug"]), ("Provincetown", "MA", "provincetown-ma"))
        self.assertTrue(ptown["coastal"])
        self.assertTrue(ptown["is_customer"])
        self.assertEqual(ptown["public_facts_count"], 0)

        # Second town (Wellfleet, MA non-customer public TownSheet example)
        wellfleet = by_geoid["2500174385"]
        self.assertEqual((wellfleet["name"], wellfleet["state"], wellfleet["suggested_slug"]), ("Wellfleet", "MA", "wellfleet-ma"))
        self.assertFalse(wellfleet["is_customer"])
        self.assertGreater(wellfleet["public_facts_count"], 0)

        # Ambiguous name lookup ("Falmouth" exists in both MA and ME; must disambiguate via GEOID/state)
        falmouths = [row for row in self.sample if row["name"] == "Falmouth"]
        self.assertEqual(len(falmouths), 2)
        self.assertEqual({row["geoid"]: row["state"] for row in falmouths}, {"2500123105": "MA", "2300524495": "ME"})
        self.assertEqual({row["suggested_slug"] for row in falmouths}, {"falmouth-ma", "falmouth-me"})

    def test_prod_vs_staging_fields_and_privacy_boundary(self):
        self.assertIn("coastal", self.boundaries["rights"]["fields"])
        self.assertIn("tl_2024_us_coastline.zip", self.boundaries["transformation"])
        for row in self.sample:
            self.assertNotIn("quote", row)
            self.assertNotIn("confidence", row)
            self.assertNotIn("notes", row)
            self.assertNotIn("email", row)

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["towns"]), encoding="utf-8")
            (root / "inventory/towns").mkdir(parents=True)
            (root / "inventory/towns/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.boundaries, self.facts):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            data_dst = root / "products/towns/data/public-facts-sample.json"
            data_dst.parent.mkdir(parents=True, exist_ok=True)
            data_dst.write_bytes((ROOT / "products/towns/data/public-facts-sample.json").read_bytes())

            # Stub upstream reads for isolated integrity verification
            for uid, owner in (
                ("boundaries.reference", "habitat"),
                ("basemap.street", "chart"),
                ("basemap.nautical", "chart"),
            ):
                stub = {
                    **self.boundaries,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "towns"],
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
