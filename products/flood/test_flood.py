"""Verification tests for flood (#24): MacMillan flood comparison and exposure."""

import csv
import json
import subprocess
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
FLOOD_DIR = Path(__file__).resolve().parent
INV_DIR = ROOT / "inventory" / "flood"
MACMILLAN = ROOT.parent / "macmillan"
PROD_REV = "ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0"


def cell_center(x_min: float, z_min: float, dx: float, dz: float, row: int, col: int) -> tuple[float, float]:
    return x_min + (col + 0.5) * dx, z_min + (row + 0.5) * dz


def deduplicated_parcel_value(records: list[dict]) -> int:
    seen: set[str] = set()
    total = 0
    for rec in records:
        val = rec.get("total_val") or 0
        loc = rec.get("loc_id")
        if loc:
            if loc not in seen:
                seen.add(loc)
                total += val
        else:
            total += val
    return total


class FloodProductTests(unittest.TestCase):
    def test_records_specs_and_deduplication_contract(self):
        expected_consumers = ["flood", "wind", "pack"]
        for pid in ("flood.reach", "flood.scenarios", "flood.exposure", "flood.reference"):
            rec = json.loads(
                (FLOOD_DIR / "records" / pid / "2026-12-14.1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["owner"], "flood")
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], expected_consumers)
            self.assertEqual(rec["spatial"]["vertical"]["datum"], "NAVD88")
            self.assertEqual(rec["spatial"]["vertical"]["units"], "ft")
            if pid == "flood.scenarios":
                self.assertTrue(rec["synthetic"])
                self.assertEqual(rec["time"]["meaning"], "scenario")

        specs = json.loads((FLOOD_DIR / "data" / "flood_grid_specs.json").read_text(encoding="utf-8"))
        self.assertEqual(len(specs), 6)
        by_layer = {s["layer"]: s for s in specs}
        self.assertEqual((by_layer["demTown"]["dx_ft"], by_layer["demCore"]["dx_ft"]), (62.5, 31.25))
        self.assertEqual(cell_center(-20000.0, -14000.0, 62.5, 62.5, 0, 0), (-19968.75, -13968.75))
        self.assertEqual(cell_center(-8000.0, -6000.0, 31.25, 31.25, 0, 0), (-7984.375, -5984.375))

        with (FLOOD_DIR / "data" / "exposure_benchmarks.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertTrue(rows)
        self.assertTrue(all(r["exposure_basis"] == "modeled_parcel_deduplicated_not_observed" for r in rows))

        # Verify parcel deduplication contract on multi-structure shared LOC_ID
        sample_assets = [
            {"id": "b1", "loc_id": "M_100_200", "total_val": 1000000},
            {"id": "b2", "loc_id": "M_100_200", "total_val": 1000000},
            {"id": "b3", "loc_id": None, "total_val": 250000},
        ]
        self.assertEqual(deduplicated_parcel_value(sample_assets), 1250000)

        deps = json.loads((INV_DIR / "dependencies.json").read_text(encoding="utf-8"))
        read_ids = {r["id"] for r in deps["reads"]}
        self.assertTrue({"terrain.topobathy", "property.buildings", "infrastructure.roads"} <= read_ids)

    def test_macmillan_flood_grids_if_present(self):
        if not (MACMILLAN / ".git").exists():
            self.skipTest("macmillan sibling checkout not present")

        def load_i16(path: str) -> np.ndarray:
            raw = subprocess.check_output(["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:{path}"])
            arr = np.frombuffer(raw, dtype="<i2").reshape(384, 512)
            self.assertEqual(int((arr == -32768).sum()), 0)
            return arr.astype(np.float64) * 0.02

        dem_town = load_i16("public/data/flood/dem_town.bin")
        dem_core = load_i16("public/data/flood/dem_core.bin")
        reach_town = load_i16("public/data/flood/reach_baseline_town.bin")
        reach_core = load_i16("public/data/flood/reach_baseline_core.bin")
        all_town = load_i16("public/data/flood/scenarios/all_town.bin")

        self.assertEqual(dem_town.shape, (384, 512))
        self.assertEqual(dem_core.shape, (384, 512))
        self.assertTrue((reach_town >= dem_town - 0.021).all())
        self.assertTrue((reach_core >= dem_core - 0.021).all())

        # Disconnected depression check (terrain blocks passive flood below crest)
        disconnected = np.argwhere((reach_town - dem_town) > 2.0)
        self.assertGreater(len(disconnected), 10000)

        # Intervention difference check (combined barriers raise reach elevation)
        interv = np.argwhere((all_town - reach_town) > 0.5)
        self.assertGreater(len(interv), 500)

        # Parcel deduplication check against asset_exposure.json
        exp = json.loads(
            subprocess.check_output(
                ["git", "-C", str(MACMILLAN), "show", f"{PROD_REV}:public/data/flood/asset_exposure.json"],
                text=True,
            )
        )
        seen: set[str] = set()
        dedup_val = 0
        for b in exp["buildings"]:
            tv = b.get("totalVal") or 0
            loc = b.get("locId")
            if loc:
                if loc not in seen:
                    seen.add(loc)
                    dedup_val += tv
            else:
                dedup_val += tv
        self.assertEqual(dedup_val, exp["summary"]["totalPropValUsd"])
        self.assertEqual(dedup_val, 5940321310)


if __name__ == "__main__":
    unittest.main()
