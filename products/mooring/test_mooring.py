import copy
import json
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import shape

from scripts.catalog.checks import geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load


def find_duplicate_positions(features, precision=6):
    """Return duplicate rounded (lon, lat) point or centroid coordinates."""
    seen = {}
    duplicates = []
    for idx, feat in enumerate(features):
        geom = shape(feat["geometry"])
        pt = geom if geom.geom_type == "Point" else geom.centroid
        key = (round(pt.x, precision), round(pt.y, precision))
        if key in seen:
            duplicates.append((seen[key], idx, key))
        else:
            seen[key] = idx
    return duplicates


class MooringCatalogTests(unittest.TestCase):
    def setUp(self):
        self.evidence_v0 = load(ROOT / "products/mooring/records/harbor.mooring-evidence/2026-12-14.0.json")
        self.evidence = load(ROOT / "products/mooring/records/harbor.mooring-evidence/2026-12-14.1.json")
        self.design = load(ROOT / "products/mooring/records/harbor.field-design/2026-12-14.1.json")
        self.evidence_rows = load(ROOT / "products/mooring/data/mooring_evidence_sources.json")
        self.design_fc = load(ROOT / "products/mooring/data/field_design_sample.geojson")
        self.deps = load(ROOT / "inventory/mooring/dependencies.json")

    def _build_isolated_root(self, tmp):
        root = Path(tmp)
        (root / "inventory/coverage").mkdir(parents=True)
        (root / "inventory/coverage/keys.json").write_text(json.dumps(["mooring"]), encoding="utf-8")
        (root / "inventory/mooring").mkdir(parents=True)
        (root / "inventory/mooring/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")
        for rec in (self.evidence_v0, self.evidence, self.design):
            dst = root / "products/mooring/records" / rec["id"] / f"{rec['edition']}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(rec), encoding="utf-8")
        for fname in ("mooring_evidence_sources.json", "field_design_sample.geojson"):
            dst = root / "products/mooring/data" / fname
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((ROOT / "products/mooring/data" / fname).read_bytes())
        return root

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)

    def test_multi_revision_redacted_lineage(self):
        self.assertEqual(self.evidence_v0["status"], "excluded")
        self.assertEqual(self.evidence_v0["distribution"]["kind"], "metadata")
        self.assertEqual(self.evidence["status"], "approved")
        self.assertTrue(self.evidence["synthetic"])
        self.assertEqual(
            self.evidence["supersedes"],
            {"id": "harbor.mooring-evidence", "edition": "2026-12-14.0"},
        )

        # Derived revision referencing a synthetic parent must preserve synthetic=True
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            derived = copy.deepcopy(self.evidence)
            derived["edition"] = "2026-12-14.2"
            derived["supersedes"] = {"id": "harbor.mooring-evidence", "edition": "2026-12-14.1"}
            derived["parents"] = [{"id": "harbor.mooring-evidence", "edition": "2026-12-14.1"}]
            derived["synthetic"] = False
            derived["time"] = {"meaning": "derived", "basis": "UTC"}
            dst = root / "products/mooring/records" / derived["id"] / f"{derived['edition']}.json"
            dst.write_text(json.dumps(derived), encoding="utf-8")
            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                integrity(catalog)

    def test_register_rows_and_zero_pii_in_public_artifacts(self):
        rows = {r["register_row"]: r for r in self.evidence_rows}
        for key in ("gis-reg-16", "gis-reg-17", "gis-reg-22", "gis-reg-33"):
            self.assertIn(key, rows)
            self.assertEqual(rows[key]["publication_clearance"], "excluded")
        self.assertIn("0-byte Rental Mooring Fields.geojson", " ".join(self.deps["exclusions"]))
        self.assertIn("ptown_moorings_20251204.gpkg", " ".join(self.deps["exclusions"]))

        forbidden_keys = {"holder", "owner", "vessel", "permit_number", "email", "phone", "password", "balance"}
        for row in self.evidence_rows:
            self.assertTrue(forbidden_keys.isdisjoint(row.keys()))
        for feat in self.design_fc["features"]:
            self.assertTrue(forbidden_keys.isdisjoint(feat["properties"].keys()))
            self.assertTrue(feat["properties"]["pii_redacted"])

    def test_duplicate_spatial_positions_detected(self):
        # Cleared fixture features have distinct spatial centroids
        self.assertEqual(find_duplicate_positions(self.design_fc["features"]), [])

        # Synthetic duplicate mooring coordinate fixture must be detected
        dup_points = [
            {
                "type": "Feature",
                "properties": {"synthetic_id": "SYNTH-M-01"},
                "geometry": {"type": "Point", "coordinates": [-70.180100, 42.047500]},
            },
            {
                "type": "Feature",
                "properties": {"synthetic_id": "SYNTH-M-02"},
                "geometry": {"type": "Point", "coordinates": [-70.180100, 42.047500]},
            },
        ]
        dups = find_duplicate_positions(dup_points)
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0][:2], (0, 1))

    def test_negative_duplicate_edition_and_unresolved_link_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            dup = copy.deepcopy(self.evidence)
            dup["owner"] = "inventory"
            dst = root / "products/inventory/records" / dup["id"] / f"{dup['edition']}.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(dup), encoding="utf-8")
            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                integrity(catalog)

        # Unresolved parent edition link rejected
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            bad = copy.deepcopy(self.design)
            bad["parents"] = [{"id": "harbor.mooring-evidence", "edition": "2026-12-99.9"}]
            dst = root / "products/mooring/records" / bad["id"] / f"{bad['edition']}.json"
            dst.write_text(json.dumps(bad), encoding="utf-8")
            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                integrity(catalog)

    def test_negative_missing_crs_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            bad = copy.deepcopy(self.design)
            bad["spatial"]["native_crs"] = "unknown"
            dst = root / "products/mooring/records" / bad["id"] / f"{bad['edition']}.json"
            dst.write_text(json.dumps(bad), encoding="utf-8")
            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                geospatial(catalog)

    def test_negative_unreviewed_promotion_and_unapproved_parent_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            bad = copy.deepcopy(self.design)
            bad["rights"]["review"] = "pending"
            dst = root / "products/mooring/records" / bad["id"] / f"{bad['edition']}.json"
            dst.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                Catalog.read(root)

        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            child = copy.deepcopy(self.design)
            child["parents"] = [{"id": self.evidence_v0["id"], "edition": self.evidence_v0["edition"]}]
            c_dst = root / "products/mooring/records" / child["id"] / f"{child['edition']}.json"
            c_dst.write_text(json.dumps(child), encoding="utf-8")

            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                integrity(catalog)

    def test_negative_privacy_leak_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._build_isolated_root(tmp)
            leak_key = "_".join(["owner", "name"])
            (root / "inventory/mooring/leak.txt").write_text(f"redacted check {leak_key}\n", encoding="utf-8")
            catalog = Catalog.read(root)
            with self.assertRaises(ValueError):
                publication(catalog)


if __name__ == "__main__":
    unittest.main()
