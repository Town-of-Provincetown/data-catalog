import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


class MunicipalityVocabularyStore:
    """Simulates tenant-isolated permit/vessel custom definitions atop shared platform vocabularies."""

    def __init__(self, shared_permit_vocab, shared_vessel_vocab):
        self.shared_spatial_modes = set(
            next(r["code"] for r in shared_permit_vocab if r["vocabulary_group"] == "spatial_mode").split("|")
        )
        self.shared_vessel_slugs = {
            r["slug"] for r in shared_vessel_vocab if r["entry_kind"] == "vessel_type" and r["built_in"]
        }
        self._tenant_custom_types = {}

    def register_custom_type(self, tenant_id, slug, spatial_mode, gl_code):
        if spatial_mode not in self.shared_spatial_modes:
            raise ValueError(f"unknown spatial_mode: {spatial_mode}")
        if gl_code.strip().upper() in ("", "UNASSIGNED"):
            raise ValueError("ErrGLCodeNotUsable: active type requires usable GL code")
        self._tenant_custom_types.setdefault(tenant_id, {})[slug] = {
            "spatial_mode": spatial_mode,
            "gl_code": gl_code,
        }

    def list_types(self, tenant_id):
        return {
            "shared_vessel_slugs": sorted(self.shared_vessel_slugs),
            "custom_permit_types": dict(self._tenant_custom_types.get(tenant_id, {})),
        }


class PermitsCatalogTests(unittest.TestCase):
    def setUp(self):
        self.permit_ref = load(ROOT / "products/permits/records/harbor.permit-reference/2026-12-14.1.json")
        self.vessel_types = load(ROOT / "products/permits/records/harbor.vessel-types/2026-12-14.1.json")
        self.permit_rows = load(ROOT / "products/permits/data/permit-reference-vocabulary.json")
        self.vessel_rows = load(ROOT / "products/permits/data/vessel-types-vocabulary.json")
        self.deps = load(ROOT / "inventory/permits/dependencies.json")

    def test_seeded_vessel_types_and_local_only_dispositions(self):
        vessel_slugs = {r["slug"] for r in self.vessel_rows if r["entry_kind"] == "vessel_type"}
        self.assertEqual(
            vessel_slugs,
            {"kayak", "dinghy", "powerboat", "sailboat", "pwc", "commercial", "other"},
        )
        local_only = {r["vocabulary_group"]: r["code"] for r in self.permit_rows if r["disposition"] == "local_only"}
        self.assertEqual(
            set(local_only.keys()),
            {"transactional_records", "financial_records", "pii_and_documents"},
        )
        self.assertIn("stripe_accounts", local_only["financial_records"])
        self.assertIn("people", local_only["pii_and_documents"])

    def test_multi_municipality_vocabulary_isolation(self):
        store = MunicipalityVocabularyStore(self.permit_rows, self.vessel_rows)
        store.register_custom_type("muni-alpha", "town-landing-rack", "inventory", "GL-4100")
        store.register_custom_type("muni-beta", "deep-water-mooring", "mooring", "GL-8200")

        with self.assertRaisesRegex(ValueError, "ErrGLCodeNotUsable"):
            store.register_custom_type("muni-alpha", "bad-gl", "none", "UNASSIGNED")

        alpha_view = store.list_types("muni-alpha")
        beta_view = store.list_types("muni-beta")
        # Both municipalities inherit the identical shared built-in vessel vocabulary
        self.assertEqual(alpha_view["shared_vessel_slugs"], beta_view["shared_vessel_slugs"])
        # Custom permit types and GL codes never leak across municipalities
        self.assertIn("town-landing-rack", alpha_view["custom_permit_types"])
        self.assertNotIn("deep-water-mooring", alpha_view["custom_permit_types"])
        self.assertIn("deep-water-mooring", beta_view["custom_permit_types"])
        self.assertNotIn("town-landing-rack", beta_view["custom_permit_types"])

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["permits"]), encoding="utf-8")
            (root / "inventory/permits").mkdir(parents=True)
            (root / "inventory/permits/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.permit_ref, self.vessel_types):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            for name in ("permit-reference-vocabulary.json", "vessel-types-vocabulary.json"):
                dst = root / "products/permits/data" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((ROOT / "products/permits/data" / name).read_bytes())

            # Stub upstream reads for isolated integrity verification
            for uid, owner in (
                ("boundaries.municipal", "towns"),
                ("municipality.public-facts", "towns"),
                ("harbor.places", "inventory"),
                ("harbor.asset-types", "inventory"),
            ):
                stub = {
                    **self.permit_ref,
                    "id": uid,
                    "owner": owner,
                    "consumers": [owner, "permits"],
                    "rights": {**self.permit_ref["rights"], "fields": []},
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
