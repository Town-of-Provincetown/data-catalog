"""Verification tests for world (#21): MacMillan globe and approach imagery."""

import json
import math
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORLD_DIR = Path(__file__).resolve().parent
INV_DIR = ROOT / "inventory" / "world"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"

E0 = 1013485.78
N0 = 2846356.57


def grid_convergence_rad(lng_deg: float) -> float:
    deg = math.pi / 180.0
    f = 1.0 / 298.257222101
    e = math.sqrt(2.0 * f - f * f)
    m = lambda phi: math.cos(phi) / math.sqrt(1.0 - e * e * math.sin(phi) ** 2)
    t = lambda phi: math.tan(math.pi / 4.0 - phi / 2.0) / (
        ((1.0 - e * math.sin(phi)) / (1.0 + e * math.sin(phi))) ** (e / 2.0)
    )
    phi1 = (41.0 + 43.0 / 60.0) * deg
    phi2 = (42.0 + 41.0 / 60.0) * deg
    n = (math.log(m(phi1)) - math.log(m(phi2))) / (math.log(t(phi1)) - math.log(t(phi2)))
    return n * (lng_deg - (-71.5)) * deg


def latlon_to_tile(lat: float, lon: float, z: int) -> tuple[int, int]:
    n = 2**z
    tx = int((lon + 180.0) / 360.0 * n)
    lat_r = math.radians(lat)
    ty = int((1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * n)
    return tx, ty


class WorldProductTests(unittest.TestCase):
    def test_records_and_consumers(self):
        expected_consumers = ["world", "terrain", "pack", "chart", "qgis"]
        for pid in ("imagery.satellite", "imagery.aerial"):
            rec = json.loads(
                (WORLD_DIR / "records" / pid / "2026-12-14.1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["owner"], "world")
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)
            self.assertEqual(rec["rights"]["redistribution"], "prohibited")
            self.assertEqual(rec["rights"]["review"], "approved")
            self.assertEqual(rec["spatial"]["horizontal_units"], "metre")

        deps = json.loads((INV_DIR / "dependencies.json").read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "world")
        self.assertIn(PROD_REV, deps["revision"])
        self.assertEqual(
            {r["id"] for r in deps["reads"]},
            {"imagery.satellite", "imagery.aerial"},
        )

    def test_tile_addressing_and_convergence(self):
        # Provincetown Pier (~42.0497 N, -70.1835 W) at MassGIS z16
        tx, ty = latlon_to_tile(42.0497, -70.1835, 16)
        self.assertEqual((tx, ty), (19991, 24315))
        # NAD83 MA Mainland central meridian is -71.5 deg; at -70.1835 deg convergence > 0
        conv_deg = math.degrees(grid_convergence_rad(-70.1835))
        self.assertGreater(conv_deg, 0.8)
        self.assertLess(conv_deg, 1.0)

    def test_macmillan_earth_and_approach_if_present(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")
        manifest_raw = subprocess.check_output(
            ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/earth/approach/manifest.json"],
            text=True,
        )
        manifest = json.loads(manifest_raw)
        self.assertEqual(manifest["crs"], "EPSG:2249")
        self.assertEqual(len(manifest["levels"]), 9)
        tiers = {lvl["tier"] for lvl in manifest["levels"]}
        self.assertEqual(tiers, {"town", "waterfront", "pier"})

        # Check all 21 offline globe tiles + 2 regional excerpts exist in prod tree
        tree = subprocess.check_output(
            ["git", "-C", str(MACMILLAN), "ls-tree", "-r", "--name-only", PROD_REV, "public/data/earth"],
            text=True,
        ).splitlines()
        jpgs = [p for p in tree if p.endswith(".jpg") and "/approach/" not in p]
        self.assertEqual(len(jpgs), 23)  # 1 + 4 + 16 tiles + cape.jpg + northeast.jpg


if __name__ == "__main__":
    unittest.main()
