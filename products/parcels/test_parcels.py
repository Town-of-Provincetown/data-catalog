import csv
import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import PRIVATE, geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


def join_parcel_sample(parcels_fc, assess_rows, addresses_rows):
    """Join cleared parcel geometries to non-PII assessor and address rows strictly on LOC_ID."""
    assess_by_loc = {row["loc_id"]: row for row in assess_rows}
    addr_by_loc = {row["loc_id"]: row for row in addresses_rows}
    joined = {}
    for feat in parcels_fc["features"]:
        props = feat["properties"]
        loc_id = props["loc_id"]
        ass = assess_by_loc.get(loc_id)
        addr = addr_by_loc.get(loc_id)
        joined[loc_id] = {
            "poly_type": props["poly_type"],
            "join_case": props["join_case"],
            "assess_accounts": int(ass["n_accounts"]) if ass else 0,
            "bldg_val": int(ass["bldg_val"]) if ass else 0,
            "total_val": int(ass["total_val"]) if ass else 0,
            "town_address": addr["town_address"] if addr else "",
            "massgis_site_addr": addr["massgis_site_addr"] if addr else "",
        }
    unmatched_assess = [r["loc_id"] for r in assess_rows if r["loc_id"] not in joined]
    return joined, unmatched_assess


class ParcelsCatalogTests(unittest.TestCase):
    def setUp(self):
        self.parcels = load(ROOT / "products/parcels/records/property.parcels/2026-12-14.1.json")
        self.assessments = load(ROOT / "products/parcels/records/property.assessments/2026-12-14.1.json")
        self.addresses = load(ROOT / "products/parcels/records/property.addresses/2026-12-14.1.json")
        self.exports = load(ROOT / "products/parcels/records/property.parcel-exports/2026-12-14.1.json")
        self.structures_missing = load(
            ROOT / "products/parcels/records/property.structures-2025/2026-12-14.1.json"
        )
        self.deps = load(ROOT / "inventory/parcels/dependencies.json")
        self.parcels_fc = load(ROOT / "products/parcels/data/parcel_join_sample.geojson")
        with (ROOT / "products/parcels/data/assessments_join_sample.csv").open(encoding="utf-8") as fh:
            self.assess_rows = list(csv.DictReader(fh))
        with (ROOT / "products/parcels/data/addresses_sample.csv").open(encoding="utf-8") as fh:
            self.addr_rows = list(csv.DictReader(fh))

    def test_crs_reconciliation_and_missing_structures25(self):
        self.assertEqual(self.parcels["spatial"]["native_crs"], "EPSG:26986")
        self.assertEqual(self.parcels["spatial"]["working_crs"], "EPSG:2249")
        self.assertEqual(self.parcels["spatial"]["horizontal_units"], "metre")
        self.assertEqual(self.structures_missing["status"], "excluded")
        self.assertEqual(self.structures_missing["distribution"]["kind"], "metadata")

    def test_loc_id_join_semantics_and_pii_allowlist(self):
        joined, unmatched_assess = join_parcel_sample(self.parcels_fc, self.assess_rows, self.addr_rows)

        # Shared parcel (multiple buildings in built share 1 LOC_ID and 1 assess account)
        shared = joined["M_308026_866032"]
        self.assertEqual(shared["join_case"], "shared_parcel_multiple_buildings")
        self.assertEqual(shared["assess_accounts"], 1)
        self.assertEqual(shared["bldg_val"], 7724300)

        # Condo multi-account parcel (13 assessor units map to 1 parcel polygon)
        condo = joined["M_308090_866752"]
        self.assertEqual(condo["join_case"], "condo_multi_account")
        self.assertEqual(condo["assess_accounts"], 13)
        self.assertEqual(condo["bldg_val"], 21323200)
        self.assertNotEqual(condo["town_address"], condo["massgis_site_addr"])

        # Unmatched TaxPar PRIV_ROW polygon (no assessor row)
        priv_row = joined["M_308681_867807"]
        self.assertEqual(priv_row["poly_type"], "PRIV_ROW")
        self.assertEqual(priv_row["assess_accounts"], 0)

        # Assess-only LOC_ID absent from TaxPar sample
        self.assertEqual(unmatched_assess, ["M_307728_866824"])

        # Verify no personal owner fields leak into cleared sample outputs
        disallowed = {"OWNER1", "OWN_ADDR", "OWN_CITY", "OWN_STATE", "OWN_ZIP", "OWN_CO"}
        for feat in self.parcels_fc["features"]:
            self.assertTrue(disallowed.isdisjoint(feat["properties"].keys()))
        for row in self.assess_rows:
            self.assertTrue(disallowed.isdisjoint(row.keys()))

    def test_private_regex_on_parcels_files(self):
        for area in ("products/parcels", "inventory/parcels"):
            for path in (ROOT / area).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {path}")

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["parcels"]), encoding="utf-8")
            (root / "inventory/parcels").mkdir(parents=True)
            (root / "inventory/parcels/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (
                self.parcels,
                self.assessments,
                self.addresses,
                self.exports,
                self.structures_missing,
            ):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            for name in (
                "parcel_join_sample.geojson",
                "assessments_join_sample.csv",
                "addresses_sample.csv",
            ):
                dst = root / "products/parcels/data" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((ROOT / "products/parcels/data" / name).read_bytes())

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
