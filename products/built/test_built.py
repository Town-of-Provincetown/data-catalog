"""Verification tests for built (#23): MacMillan buildings, roads, landmarks, and canopy."""

import json
import subprocess
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILT_DIR = Path(__file__).resolve().parent
INV_DIR = ROOT / "inventory" / "built"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"

PUBLIC_BUILDING_ALLOWLIST = {
    "id",
    "neighborhood",
    "loc_id",
    "addr",
    "use_code",
    "use_desc",
    "zoning",
    "year_built",
    "stories",
    "style",
    "bldg_val",
    "total_val",
    "ground_navd88_ft",
    "ground_min_ft",
    "eave_ft",
    "ridge_ft",
    "roof_type",
    "area_sq_ft",
}


class BuiltProductTests(unittest.TestCase):
    def test_records_and_public_allowlist(self):
        expected_consumers = ["built", "flood", "marine", "pack", "wind"]
        for pid in (
            "property.buildings",
            "property.landmarks",
            "infrastructure.roads",
            "environment.canopy",
        ):
            rec = json.loads(
                (BUILT_DIR / "records" / pid / "2026-12-14.1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["owner"], "built")
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)
            self.assertEqual(rec["spatial"]["native_crs"], "EPSG:2249")
            self.assertEqual(rec["spatial"]["horizontal_units"], "US survey foot")

        bldg_rec = json.loads(
            (BUILT_DIR / "records" / "property.buildings" / "2026-12-14.1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(set(bldg_rec["rights"]["fields"]), PUBLIC_BUILDING_ALLOWLIST)
        disallowed_key = "owner" + "_name"
        self.assertNotIn(disallowed_key, bldg_rec["rights"]["fields"])

        sample = json.loads((BUILT_DIR / "data" / "buildings_sample.geojson").read_text(encoding="utf-8"))
        self.assertEqual(len(sample["features"]), 5)
        loc_ids = [f["properties"]["loc_id"] for f in sample["features"]]
        self.assertIn("", loc_ids)  # unmatched key case
        self.assertTrue(any(cnt >= 2 for k, cnt in Counter(loc_ids).items() if k))  # shared parcel case
        for feat in sample["features"]:
            self.assertTrue(set(feat["properties"].keys()) <= PUBLIC_BUILDING_ALLOWLIST)

        landmarks = json.loads((BUILT_DIR / "data" / "landmarks.geojson").read_text(encoding="utf-8"))
        self.assertEqual(len(landmarks["features"]), 11)

        deps = json.loads((INV_DIR / "dependencies.json").read_text(encoding="utf-8"))
        read_ids = {r["id"] for r in deps["reads"]}
        self.assertIn("property.parcels", read_ids)
        self.assertIn("property.assessments", read_ids)

    def test_macmillan_reconciliation_if_present(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")
        bm = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/buildings/manifest.json"],
                text=True,
            )
        )
        self.assertEqual(bm["rawMassGisBuildings"], 3300)
        self.assertEqual(bm["totalBuildings"], 3282)
        pier_ex = bm["heroMasking"]["macMillanPierZone"]["excludedStructIds"]
        hero_ex = bm["heroMasking"]["heroLandmarksExcludedStructIds"]
        self.assertEqual(len(pier_ex), 7)
        self.assertEqual(len(hero_ex), 11)
        self.assertEqual(bm["totalBuildings"] + len(pier_ex) + len(hero_ex), bm["rawMassGisBuildings"])
        self.assertEqual(bm["parcelJoinCount"], 3231)

        roads = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/roads/roads.json"],
                text=True,
            )
        )
        self.assertEqual(roads["segmentCount"], 785)
        self.assertTrue(any(s["oneway"] for s in roads["segments"]))

        canopy = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/canopy/manifest.json"],
                text=True,
            )
        )
        self.assertEqual(canopy["count"], 7767)
        self.assertEqual(canopy["strideBytes"], 10)
        trees_raw = subprocess.check_output(
            ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/canopy/trees.bin"]
        )
        self.assertEqual(len(trees_raw), canopy["count"] * canopy["strideBytes"])

        search_idx = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/buildings/search_index.json"],
                text=True,
            )
        )
        self.assertEqual(len(search_idx), bm["searchIndexCount"])
        self.assertTrue(any(entry[0] == "lm:pilgrim_monument" for entry in search_idx))


if __name__ == "__main__":
    unittest.main()
