import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


def rollup_tenant_places(features, tenant_slug):
    """Mirror PierKeeper RollUp + tenant RLS + public active-only pruning."""
    tenant_nodes = [f["properties"] for f in features if f["properties"]["tenant_slug"] == tenant_slug]
    active_units = [n for n in tenant_nodes if n["kind"] == "unit" and n["active"]]
    return {
        "tenant": tenant_slug,
        "codes": [n["code"] for n in active_units if n["code"]],
        "total_count": sum(n["capacity"] for n in active_units if not n["unlimited"]),
        "held": sum(n["held"] for n in active_units),
        "open_count": sum(max(n["capacity"] - n["held"], 0) for n in active_units if not n["unlimited"]),
    }


class InventoryCatalogTests(unittest.TestCase):
    def setUp(self):
        self.places = load(ROOT / "products/inventory/records/harbor.places/2026-12-14.1.json")
        self.asset_types = load(ROOT / "products/inventory/records/harbor.asset-types/2026-12-14.1.json")
        self.places_fc = load(ROOT / "products/inventory/data/synthetic-places-hierarchy.geojson")
        self.types_rows = load(ROOT / "products/inventory/data/asset-types-vocabulary.json")
        self.deps = load(ROOT / "inventory/inventory/dependencies.json")

    def test_synthetic_hierarchy_rollup_and_retired_exclusion(self):
        alpha = rollup_tenant_places(self.places_fc["features"], "synth-harbor-a")
        # Retired unit 099 is excluded from active capacity/open counts (2 total, 1 held, 1 open)
        self.assertEqual(alpha["total_count"], 2)
        self.assertEqual(alpha["held"], 1)
        self.assertEqual(alpha["open_count"], 1)
        self.assertEqual(alpha["codes"], ["001"])

    def test_multi_town_isolation_allows_identical_unit_codes(self):
        alpha = rollup_tenant_places(self.places_fc["features"], "synth-harbor-a")
        beta = rollup_tenant_places(self.places_fc["features"], "synth-harbor-b")
        # Code "001" is unique per municipality, so both tenants may independently use "001"
        self.assertEqual(alpha["codes"], ["001"])
        self.assertEqual(beta["codes"], ["001"])
        self.assertEqual(beta["total_count"], 1)
        self.assertEqual(beta["open_count"], 1)

    def test_staging_layers_and_planning_draft_separation(self):
        by_key = {row["asset_key"]: row for row in self.types_rows}
        self.assertEqual(by_key["staging.paton"]["availability"], "staging_only")
        self.assertEqual(by_key["staging.observed_position_check"]["operational_authority"], "inspection_overlay_never_mutates_mooring")
        self.assertIn("planning drafts", " ".join(self.deps["exclusions"]).lower())
        for feat in self.places_fc["features"]:
            self.assertNotIn("holder", feat["properties"])
            self.assertNotIn("permit_number", feat["properties"])

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["inventory"]), encoding="utf-8")
            (root / "inventory/inventory").mkdir(parents=True)
            (root / "inventory/inventory/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.places, self.asset_types):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            for name in ("synthetic-places-hierarchy.geojson", "asset-types-vocabulary.json"):
                dst = root / "products/inventory/data" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((ROOT / "products/inventory/data" / name).read_bytes())

            # Stub upstream reads for isolated integrity verification
            stubs = [
                ("harbor.mooring-evidence", "mooring"),
                ("harbor.field-design", "mooring"),
                ("infrastructure.asset-registry", "pier"),
                ("basemap.street", "chart"),
                ("basemap.nautical", "chart"),
                ("boundaries.municipal", "towns"),
                ("municipality.public-facts", "towns"),
                ("survey.layer-contract", "surveys"),
                ("survey.depth-tile", "surveys"),
            ]
            for uid, owner in stubs:
                stub = {
                    **self.asset_types,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "inventory"],
                    "rights": {**self.asset_types["rights"], "fields": []},
                    "distribution": {
                        "kind": "reference",
                        "url": "https://example.org/stub",
                        "recipe": "Isolated test stub",
                    },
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
