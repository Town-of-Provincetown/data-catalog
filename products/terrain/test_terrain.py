"""Verification tests for terrain (#22): MacMillan terrain and coastal structures."""

import csv
import json
import math
import subprocess
import unittest
from pathlib import Path

import numpy as np
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[2]
TERRAIN_DIR = Path(__file__).resolve().parent
INV_DIR = ROOT / "inventory" / "terrain"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"

E0 = 1013485.78
N0 = 2846356.57
S0 = 291.05
AZ_DEG = 129.2025
AZ_RAD = math.radians(AZ_DEG)
M_TO_FT = 3.280839895
US_SURVEY_M_TO_FT = 3937.0 / 1200.0
NAVD88_IN_MLW = 4.95
SCALE_FT = 0.02
NODATA_I16 = -32768


def town_to_sp(x: float, z: float) -> tuple[float, float]:
    return E0 + x, N0 - z


def sp_to_town(e: float, n: float) -> tuple[float, float]:
    return e - E0, -(n - N0)


def town_to_pier_local(x: float, z: float) -> tuple[float, float]:
    return (
        -x * math.cos(AZ_RAD) - z * math.sin(AZ_RAD),
        S0 + x * math.sin(AZ_RAD) - z * math.cos(AZ_RAD),
    )


def pier_local_to_town(xp: float, zp: float) -> tuple[float, float]:
    dz = zp - S0
    return (
        -xp * math.cos(AZ_RAD) + dz * math.sin(AZ_RAD),
        -xp * math.sin(AZ_RAD) - dz * math.cos(AZ_RAD),
    )


class TerrainProductTests(unittest.TestCase):
    def test_records_and_artifacts(self):
        expected_consumers = ["terrain", "built", "flood", "marine", "pack", "wind"]
        for pid in ("terrain.elevation", "terrain.topobathy", "coast.structures"):
            rec = json.loads(
                (TERRAIN_DIR / "records" / pid / "2026-12-14.1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["owner"], "terrain")
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)
            self.assertEqual(rec["spatial"]["native_crs"], "EPSG:2249")
            self.assertEqual(rec["spatial"]["horizontal_units"], "US survey foot")
            self.assertEqual(rec["spatial"]["vertical"]["datum"], "NAVD88")
            self.assertEqual(rec["spatial"]["vertical"]["units"], "ft")

        with (TERRAIN_DIR / "data" / "lod_tiles.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 29)  # 1 lod0 + 12 lod1 + 15 lod2 + 1 water_depth_grid
        self.assertEqual(sum(1 for r in rows if r["lod"] == "lod1"), 12)
        self.assertEqual(sum(1 for r in rows if r["lod"] == "lod2"), 15)

        cs = json.loads((TERRAIN_DIR / "data" / "coastal_structures.geojson").read_text(encoding="utf-8"))
        self.assertEqual(len(cs["features"]), 6)

        deps = json.loads((INV_DIR / "dependencies.json").read_text(encoding="utf-8"))
        self.assertIn("terrain.bathymetry-survey", {r["id"] for r in deps["reads"]})
        self.assertIn("imagery.aerial", {r["id"] for r in deps["reads"]})

    def test_coordinate_round_trip_and_foot_discrepancy(self):
        tr_2249_to_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
        tr_4326_to_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)

        # Land (Pilgrim Monument), Intertidal (West End beach), Harbor (off MacMillan Pier)
        points = {
            "land": (-1189.84, -432.21),
            "intertidal": (-2400.0, 2900.0),
            "harbor": (650.0, 750.0),
        }
        for label, (x, z) in points.items():
            e, n = town_to_sp(x, z)
            lon, lat = tr_2249_to_4326.transform(e, n)
            e2, n2 = tr_4326_to_2249.transform(lon, lat)
            x2, z2 = sp_to_town(e2, n2)
            self.assertAlmostEqual(x, x2, places=4, msg=f"{label} X round-trip")
            self.assertAlmostEqual(z, z2, places=4, msg=f"{label} Z round-trip")

            xp, zp = town_to_pier_local(x, z)
            x3, z3 = pier_local_to_town(xp, zp)
            self.assertAlmostEqual(x, x3, places=6, msg=f"{label} pier X round-trip")
            self.assertAlmostEqual(z, z3, places=6, msg=f"{label} pier Z round-trip")

        # Verify ~2.0 ppm M_TO_FT vs US survey foot discrepancy and NAVD88_IN_MLW
        ppm = (M_TO_FT - US_SURVEY_M_TO_FT) / US_SURVEY_M_TO_FT * 1e6
        self.assertAlmostEqual(ppm, 2.0, delta=0.05)
        self.assertAlmostEqual(0.0 + NAVD88_IN_MLW, 4.95, places=6)

    def test_macmillan_lod_tiles_if_present(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")
        manifest = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/terrain/manifest.json"],
                text=True,
            )
        )
        # Sample Land (-1189.84, -432.21) in lod2_r1_c1 (x[-4000,0], z[-2000,2000]) and Harbor (650, 750) in lod2_r1_c2
        def sample_tile(path: str, bounds: dict, nx: int, nz: int, x: float, z: float) -> float:
            raw = subprocess.check_output(["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:{path}"])
            arr = np.frombuffer(raw, dtype="<i2").reshape(nz, nx)
            self.assertEqual(int((arr == NODATA_I16).sum()), 0)
            col = round((x - bounds["xMin"]) / ((bounds["xMax"] - bounds["xMin"]) / (nx - 1)))
            row = round((z - bounds["zMin"]) / ((bounds["zMax"] - bounds["zMin"]) / (nz - 1)))
            return float(arr[row, col]) * SCALE_FT

        lod2 = manifest["lods"]["lod2"]
        t_land = next(t for t in lod2["tiles"] if t["row"] == 1 and t["col"] == 1)
        land_elev = sample_tile(
            f"public/data/terrain/{t_land['heightmap']}", t_land["bounds"], lod2["nx"], lod2["nz"], -1189.84, -432.21
        )
        self.assertGreater(land_elev, 75.0)

        t_harbor = next(t for t in lod2["tiles"] if t["row"] == 1 and t["col"] == 2)
        harbor_elev = sample_tile(
            f"public/data/terrain/{t_harbor['heightmap']}", t_harbor["bounds"], lod2["nx"], lod2["nz"], 650.0, 750.0
        )
        self.assertLess(harbor_elev, -10.0)


if __name__ == "__main__":
    unittest.main()
