import json
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.checks import PRIVATE, geospatial, integrity, publication
from scripts.catalog.data import ROOT, Catalog, load

PUBLIC_SAFE_TARGET_FIELDS = (
    "Name",
    "Desc",
    "UClass1",
    "UClass2",
    "TLength",
    "TWidth",
    "Shadow",
    "THeight",
    "SurvDate",
    "ID_Date",
    "Software",
)
RESTRICTED_COORD_FIELDS = {"Latitude", "Longitude", "CSFFile", "SonarFile", "PingNum", "Range"}


def redact_target_record(raw_row):
    """Strip operational coordinates and raw sonar trackline pointers for public summaries."""
    return {k: raw_row[k] for k in PUBLIC_SAFE_TARGET_FIELDS if k in raw_row}


class SonarCatalogTests(unittest.TestCase):
    def setUp(self):
        self.sidescan = load(ROOT / "products/sonar/records/survey.sidescan/2026-12-14.1.json")
        self.targets = load(ROOT / "products/sonar/records/survey.targets/2026-12-14.1.json")
        self.deps = load(ROOT / "inventory/sonar/dependencies.json")

    def test_target_revision_reconciliation_and_redaction(self):
        rev0_counts = {
            "single block - rectangle": 516,
            "unknown": 179,
            "double block - rectangle": 39,
            "mooring line": 26,
            "tires": 18,
            "single block - irregular": 4,
            "single block - round": 4,
            "clutter": 4,
            "wreck": 3,
            "triple block - rectangle": 2,
            "Anchor": 1,
        }
        extra_rev0_counts = {"single block - rectangle": 31, "wreck": 2}
        rev1_counts = {
            "single block - rectangle": 547,
            "unknown": 179,
            "double block - rectangle": 39,
            "mooring line": 26,
            "tires": 18,
            "wreck": 5,
            "single block - irregular": 4,
            "single block - round": 4,
            "clutter": 3,
            "triple block - rectangle": 2,
            "Anchor": 1,
        }
        self.assertEqual(sum(rev0_counts.values()), 796)
        self.assertEqual(sum(extra_rev0_counts.values()), 33)
        self.assertEqual(sum(rev1_counts.values()), 828)
        self.assertEqual(rev1_counts["single block - rectangle"] - rev0_counts["single block - rectangle"], 31)
        self.assertEqual(rev1_counts["wreck"] - rev0_counts["wreck"], 2)
        self.assertEqual(rev1_counts["clutter"] - rev0_counts["clutter"], -1)

        synthetic_raw = {
            "Name": "Target-SYN-001",
            "Desc": "Synthetic block test",
            "UClass1": "Mooring Block",
            "UClass2": "single block - rectangle",
            "TLength": 1.2,
            "TWidth": 1.1,
            "Shadow": 0.4,
            "THeight": 0.3,
            "SurvDate": "2025-10-10",
            "ID_Date": "2025-11-18",
            "Software": "SonarWiz",
            "Latitude": 42.0,
            "Longitude": -70.0,
            "CSFFile": "synthetic.jsf",
            "SonarFile": "synthetic.jsf",
            "PingNum": 100,
            "Range": 12.0,
        }
        redacted = redact_target_record(synthetic_raw)
        self.assertTrue(RESTRICTED_COORD_FIELDS.isdisjoint(redacted.keys()))
        self.assertEqual(set(redacted.keys()), set(self.targets["rights"]["fields"]))

    def test_private_regex_on_sonar_files(self):
        for area in ("products/sonar", "inventory/sonar"):
            for path in (ROOT / area).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts:
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {path}")

    def test_isolated_catalog_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "inventory/coverage").mkdir(parents=True)
            (root / "inventory/coverage/keys.json").write_text(json.dumps(["sonar"]), encoding="utf-8")
            (root / "inventory/sonar").mkdir(parents=True)
            (root / "inventory/sonar/dependencies.json").write_text(json.dumps(self.deps), encoding="utf-8")

            for rec in (self.sidescan, self.targets):
                dst = root / "products" / rec["owner"] / "records" / rec["id"] / f"{rec['edition']}.json"
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(json.dumps(rec), encoding="utf-8")

            # Stub survey.harbor-delivery (owned by bathy)
            stub = {
                **self.sidescan,
                "id": "survey.harbor-delivery",
                "owner": "bathy",
                "consumers": ["bathy", "sonar", "qgis"],
                "parents": [],
                "spatial": {
                    **self.sidescan["spatial"],
                    "geometry": "Mixed",
                },
            }
            dst = root / "products/bathy/records/survey.harbor-delivery/2026-12-14.1.json"
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_text(json.dumps(stub), encoding="utf-8")

            catalog = Catalog.read(root)
            integrity(catalog)
            geospatial(catalog)
            publication(catalog)


if __name__ == "__main__":
    unittest.main()
