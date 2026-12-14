"""Verification suite for pier (#28): public reference round-trip, joins, section dims, and exclusions."""

import json
import math
import unittest
from pathlib import Path
from pyproj import Transformer

ROOT = Path(__file__).resolve().parents[2]
PIER_DIR = Path(__file__).resolve().parent
RECORDS_DIR = PIER_DIR / "records"
DATA_DIR = PIER_DIR / "data"
DEPS_PATH = ROOT / "inventory" / "pier" / "dependencies.json"

E0 = 1013485.78
N0 = 2846356.57
S0 = 291.05
AZ_RAD = math.radians(129.2025)
UX, UY = math.sin(AZ_RAD), math.cos(AZ_RAD)
EX, EY = -UY, UX
NAVD88_IN_MLW = 4.95

TO_4326 = Transformer.from_crs("EPSG:2249", "EPSG:4326", always_xy=True)
TO_2249 = Transformer.from_crs("EPSG:4326", "EPSG:2249", always_xy=True)


def pier_local_to_2249(xp, zp):
    dz = zp - S0
    return E0 + dz * UX + xp * EX, N0 + dz * UY + xp * EY


def epsg2249_to_pier_local(e, n):
    de = e - E0
    dn = n - N0
    xp = de * EX + dn * EY
    zp = S0 + de * UX + dn * UY
    return xp, zp


class TestPierSurvey(unittest.TestCase):
    def test_records_and_dependencies_contract(self):
        deps = json.loads(DEPS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "pier")
        self.assertEqual(
            {(r["id"], r["edition"]) for r in deps["reads"]},
            {
                ("harbor.reconstruction", "2026-12-14.1"),
                ("harbor.float-layout", "2026-12-14.1"),
            },
        )
        pier_rec = json.loads((RECORDS_DIR / "infrastructure.pier" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        reg_rec = json.loads((RECORDS_DIR / "infrastructure.asset-registry" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        self.assertEqual(pier_rec["consumers"], ["pier", "marine", "pack"])
        self.assertEqual(reg_rec["consumers"], ["pier", "relay", "pack", "inventory"])
        self.assertEqual(reg_rec["distribution"]["kind"], "metadata")
        self.assertEqual(reg_rec["rights"]["access"], "restricted")

    def test_reference_point_round_trip_and_joins(self):
        fc = json.loads((DATA_DIR / "pier_reference.geojson").read_text(encoding="utf-8"))
        features = fc["features"]
        self.assertEqual(len(features), 93)

        by_id = {}
        for feat in features:
            fid = feat["properties"]["feature_id"]
            self.assertNotIn(fid, by_id, f"Duplicate feature_id {fid}")
            by_id[fid] = feat

        # Control points A-I round-trip through EPSG:2249 <-> EPSG:4326 <-> Pier-local
        ctrl_pts = [f for f in features if f["properties"]["category"] == "control_point"]
        self.assertEqual(len(ctrl_pts), 9)
        for cp in ctrl_pts:
            lon, lat = cp["geometry"]["coordinates"]
            e_rt, n_rt = TO_2249.transform(lon, lat)
            xp_rt, zp_rt = epsg2249_to_pier_local(e_rt, n_rt)
            self.assertAlmostEqual(xp_rt, cp["properties"]["x_pier_ft"], delta=0.05)
            self.assertAlmostEqual(zp_rt, cp["properties"]["station_ft"], delta=0.05)

        # Public marina reference point N42 02.891 W070 11.132 round trip
        ref_lon = -(70.0 + 11.132 / 60.0)
        ref_lat = 42.0 + 2.891 / 60.0
        e_ref, n_ref = TO_2249.transform(ref_lon, ref_lat)
        lon_back, lat_back = TO_4326.transform(e_ref, n_ref)
        self.assertAlmostEqual(lon_back, ref_lon, places=7)
        self.assertAlmostEqual(lat_back, ref_lat, places=7)

    def test_section_dimensions_and_surveyed_vs_modeled(self):
        fc = json.loads((DATA_DIR / "pier_reference.geojson").read_text(encoding="utf-8"))
        by_id = {f["properties"]["feature_id"]: f["properties"] for f in fc["features"]}

        bents = [p for p in by_id.values() if p["category"] == "bent_centerline"]
        self.assertEqual(len(bents), 70)

        # Bent 14 (Approach curve)
        b14 = by_id["bent_14"]
        self.assertEqual(b14["zone"], "approach")
        self.assertAlmostEqual(b14["station_ft"], 308.51, places=2)
        self.assertAlmostEqual(b14["width_ft"], 56.0, places=2)

        # Bent 47 (Main Pier cutaway default stop)
        b47 = by_id["bent_47"]
        self.assertEqual(b47["zone"], "main")
        self.assertAlmostEqual(b47["station_ft"], 1048.21, places=2)
        self.assertAlmostEqual(b47["width_ft"], 81.67, places=2)
        self.assertAlmostEqual(b47["elev_mlw_ft"], 16.53, places=2)
        self.assertAlmostEqual(b47["elev_navd88_ft"], 16.53 - NAVD88_IN_MLW, places=2)

        # T-Head surveyed north vs south cap elevations differ from flat 3D modeled deck (16.75 MLW)
        b55 = by_id["bent_55"]
        self.assertEqual(b55["zone"], "thead")
        self.assertAlmostEqual(b55["cap_bot_north_mlw_ft"], 12.87, places=2)
        self.assertAlmostEqual(b55["cap_bot_south_mlw_ft"], 11.97, places=2)
        self.assertEqual(b55["provenance_class"], "surveyed")

    def test_sensitive_layouts_and_private_assets_excluded(self):
        text = (DATA_DIR / "pier_reference.geojson").read_text(encoding="utf-8")
        fc = json.loads(text)
        fids = {f["properties"]["feature_id"] for f in fc["features"]}
        cats = {f["properties"]["category"] for f in fc["features"]}
        self.assertNotIn("west_float", cats)
        self.assertNotIn("deck_mac16_wharf", fids)
        self.assertNotIn("west_float_1w", fids)
        self.assertNotIn("scada:", text)


if __name__ == "__main__":
    unittest.main()
