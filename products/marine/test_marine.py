"""Verification tests for marine (#25): MacMillan harbor depth, navigation, and eelgrass."""

import json
import subprocess
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
MARINE_DIR = Path(__file__).resolve().parent
INV_DIR = ROOT / "inventory" / "marine"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"

GRID_NX = 256
GRID_NZ = 256
X_MIN = -10000.0
Z_MIN = -4000.0
DX = 70.3125
DZ = 70.3125
SCALE_FT = 0.02
NAVD88_IN_MLW = 4.95
MLLW_OFFSET_FROM_MLW = 0.33


def compute_ukc_ft(seabed_navd88_ft: float, water_level_navd88_ft: float, draft_ft: float, wave_hs_ft: float) -> dict[str, float]:
    water_depth_ft = water_level_navd88_ft - seabed_navd88_ft
    ukc_ft = water_depth_ft - draft_ft - 0.5 * wave_hs_ft
    seabed_mllw_ft = seabed_navd88_ft + NAVD88_IN_MLW + MLLW_OFFSET_FROM_MLW
    return {
        "water_depth_ft": water_depth_ft,
        "ukc_ft": ukc_ft,
        "seabed_mllw_ft": seabed_mllw_ft,
    }


class MarineProductTests(unittest.TestCase):
    def test_records_links_and_nav_aids(self):
        expected_consumers = ["marine", "pack"]
        for pid in ("marine.harbor-depth", "marine.navigation", "coast.eelgrass-state"):
            rec = json.loads(
                (MARINE_DIR / "records" / pid / "2026-12-14.1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["owner"], "marine")
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)

        nav_aids = json.loads((MARINE_DIR / "data" / "nav_aids.geojson").read_text(encoding="utf-8"))
        self.assertEqual(len(nav_aids["features"]), 10)
        buoys = [f["properties"] for f in nav_aids["features"] if f["properties"]["kind"].startswith("buoy_")]
        self.assertEqual(len(buoys), 4)
        for b in buoys:
            self.assertLessEqual(b["seabed_navd88_ft"], -14.0)

        deps = json.loads((INV_DIR / "dependencies.json").read_text(encoding="utf-8"))
        read_ids = {r["id"] for r in deps["reads"]}
        required_links = {
            "terrain.bathymetry-survey",
            "coast.eelgrass-survey",
            "property.landmarks",
            "infrastructure.pier",
            "water.observed",
            "water.astronomical",
            "water.station-pvhm3",
        }
        self.assertTrue(required_links <= read_ids)

    def test_depth_ukc_and_datum_conversion(self):
        # At seabed -18.0 ft NAVD88, water level +1.0 ft NAVD88, draft 11.0 ft, Hs 2.0 ft
        res = compute_ukc_ft(-18.0, 1.0, 11.0, 2.0)
        self.assertAlmostEqual(res["water_depth_ft"], 19.0, places=6)
        self.assertAlmostEqual(res["ukc_ft"], 7.0, places=6)
        self.assertAlmostEqual(res["seabed_mllw_ft"], -12.72, places=6)

        # Cell center formula check
        cx0 = X_MIN + 0.5 * DX
        cz0 = Z_MIN + 0.5 * DZ
        self.assertAlmostEqual(cx0, -9964.84375, places=5)
        self.assertAlmostEqual(cz0, -3964.84375, places=5)

    def test_macmillan_harbor_bathy_and_eelgrass_if_present(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")
        raw = subprocess.check_output(
            ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/marine/harbor_bathy.bin"]
        )
        self.assertEqual(len(raw), GRID_NX * GRID_NZ * 2)
        arr = np.frombuffer(raw, dtype="<i2").reshape(GRID_NZ, GRID_NX)
        self.assertEqual(int((arr == -32768).sum()), 0)
        elev = arr.astype(np.float64) * SCALE_FT
        self.assertLess(float(elev.min()), -140.0)
        self.assertGreater(float(elev.max()), 80.0)

        eel = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/marine/eelgrass.json"],
                text=True,
            )
        )
        self.assertEqual(eel["count"], 4)
        self.assertAlmostEqual(eel["totalAcres"], 592.85, places=2)


if __name__ == "__main__":
    unittest.main()
