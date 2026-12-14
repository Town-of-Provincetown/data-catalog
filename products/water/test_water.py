"""Verification tests for the water (#6) catalog survey."""

import hashlib
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
WATER_DIR = ROOT / "products" / "water"
INV_DIR = ROOT / "inventory" / "water"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def compute_surge(forecast_ft, astro_ft, delta_seconds):
    """Mirror water-level surge semantics: only compute within 1800s; missing != 0."""
    if forecast_ft is None or astro_ft is None or abs(delta_seconds) >= 1800:
        return None
    return round(forecast_ft - astro_ft, 3)


def filter_stage(rows):
    return [row for row in rows if row["primary"] > -900]


class WaterCatalogTests(unittest.TestCase):
    def test_records_and_consumers(self):
        expected = {
            "water.observed": ["water", "weather", "marine"],
            "water.forecast": ["water", "weather"],
            "water.astronomical": ["water", "weather", "replay", "marine"],
            "water.station-pvhm3": ["water", "weather", "embeds", "marine"],
        }
        manifest = load_json(INV_DIR / "dependencies.json")
        self.assertEqual(manifest["consumer"], "water")
        reads = {(r["id"], r["edition"]) for r in manifest["reads"]}
        for rec_id, consumers in expected.items():
            rec = load_json(WATER_DIR / "records" / rec_id / "2026-12-14.1.json")
            self.assertEqual(rec["owner"], "water")
            self.assertEqual(rec["consumers"], consumers)
            self.assertIn((rec_id, "2026-12-14.1"), reads)
            if rec["distribution"]["kind"] == "service":
                self.assertNotIn("observed_at", rec["time"])
                self.assertEqual(rec["role"], "service")
            self.assertNotIn("live", rec["title"].lower().split())
            self.assertNotIn("current", rec["title"].lower().split())

    def test_station_pvhm3_artifact_and_thresholds(self):
        rec = load_json(WATER_DIR / "records" / "water.station-pvhm3" / "2026-12-14.1.json")
        artifact = WATER_DIR / rec["distribution"]["path"]
        digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.assertEqual(digest, rec["distribution"]["sha256"])

        data = load_json(artifact)
        self.assertEqual(data["nwps_lid"], "PVHM3")
        self.assertEqual(data["coops_station_id"], "8446121")
        self.assertEqual(data["datum"], "MLLW")
        self.assertEqual(data["datum_epoch"], "1983-2001")
        self.assertEqual(data["units"], "ft")
        self.assertEqual(
            [
                data["action_stage_ft"],
                data["minor_flood_ft"],
                data["moderate_flood_ft"],
                data["major_flood_ft"],
            ],
            [11.5, 13.0, 14.0, 15.0],
        )
        self.assertEqual(set(data.keys()), set(rec["rights"]["fields"]))

    def test_missing_surge_not_zero_and_sentinel_filter(self):
        self.assertIsNone(compute_surge(None, 8.2, 0))
        self.assertIsNone(compute_surge(9.5, 8.2, 1800))
        self.assertEqual(compute_surge(9.5, 8.2, 600), 1.3)
        filtered = filter_stage([{"primary": -999.0}, {"primary": -900.0}, {"primary": 8.31}])
        self.assertEqual(filtered, [{"primary": 8.31}])

    def test_dst_transitions_america_new_york(self):
        ny = ZoneInfo("America/New_York")
        # Spring forward: 2026-03-08 06:00Z -> 01:00 EST; 07:00Z -> 03:00 EDT
        spring_before = datetime(2026, 3, 8, 6, 0, tzinfo=timezone.utc).astimezone(ny)
        spring_after = datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc).astimezone(ny)
        self.assertEqual((spring_before.hour, spring_after.hour), (1, 3))
        # Fall back: 2026-11-01 05:00Z -> 01:00 EDT; 06:00Z -> 01:00 EST
        fall_edt = datetime(2026, 11, 1, 5, 0, tzinfo=timezone.utc).astimezone(ny)
        fall_est = datetime(2026, 11, 1, 6, 0, tzinfo=timezone.utc).astimezone(ny)
        self.assertEqual((fall_edt.hour, fall_est.hour), (1, 1))
        self.assertNotEqual(fall_edt.utcoffset(), fall_est.utcoffset())


if __name__ == "__main__":
    unittest.main()
