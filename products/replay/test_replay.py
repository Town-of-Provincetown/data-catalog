"""Verification suite for replay (#27): July & December 2024 replay days and Long Point shorelines."""

import csv
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
REPLAY_DIR = Path(__file__).resolve().parent
RECORDS_DIR = REPLAY_DIR / "records"
DATA_DIR = REPLAY_DIR / "data"
DEPS_PATH = ROOT / "inventory" / "replay" / "dependencies.json"

NY = ZoneInfo("America/New_York")


def is_regular_day(date_str, start_utc_iso):
    start = datetime.fromisoformat(start_utc_iso.replace("Z", "+00:00"))
    end = datetime.fromtimestamp(start.timestamp() + 86400, tz=timezone.utc)
    s_ny = start.astimezone(NY)
    e_ny = end.astimezone(NY)
    return (
        s_ny.strftime("%Y-%m-%d %H:%M:%S") == f"{date_str} 00:00:00"
        and e_ny.strftime("%H:%M:%S") == "00:00:00"
        and (e_ny.date() - s_ny.date()).days == 1
    )


def sample_tide(tides, second):
    idx = min(239, second // 360)
    frac = second / 360.0 - idx
    return tides[idx] + (tides[idx + 1] - tides[idx]) * frac


def active_weather_report(weather_rows, second):
    for row in weather_rows:
        t_sec = int(row["second_offset"])
        if t_sec <= second and (second - t_sec) < 3600:
            return row
    return None


class TestReplaySurvey(unittest.TestCase):
    def test_records_and_dependencies_contract(self):
        deps = json.loads(DEPS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(deps["consumer"], "replay")
        self.assertEqual(
            {(r["id"], r["edition"]) for r in deps["reads"]},
            {
                ("water.astronomical", "2026-12-14.1"),
                ("wind.observed", "2026-12-14.1"),
            },
        )
        for rec_id in ("coast.shoreline", "harbor.replay"):
            rec = json.loads((RECORDS_DIR / rec_id / "2026-12-14.1.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["edition"], "2026-12-14.1")
            self.assertEqual(rec["consumers"], ["replay", "pack"])

    def test_july_and_december_replay_alignment_units_and_gaps(self):
        with (DATA_DIR / "harbor_replay_days.csv").open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))

        # Reject DST spring-forward (23h) and fall-back (25h) transition days
        self.assertFalse(is_regular_day("2024-03-10", "2024-03-10T05:00:00Z"))
        self.assertFalse(is_regular_day("2024-11-03", "2024-11-03T04:00:00Z"))

        expected_mllw = {
            "2024-07-15": (1.809, 2.235, 2.742),
            "2024-12-21": (3.354, 3.711, 2.221),
        }
        expected_start = {
            "2024-07-15": "2024-07-15T04:00:00Z",
            "2024-12-21": "2024-12-21T05:00:00Z",
        }

        for date_str, mllw_checks in expected_mllw.items():
            tides = [r for r in rows if r["date"] == date_str and r["record_kind"] == "tide_prediction"]
            wx = [r for r in rows if r["date"] == date_str and r["record_kind"] == "weather_observation"]
            self.assertEqual(len(tides), 241)
            self.assertEqual(len(wx), 25)
            self.assertTrue(is_regular_day(date_str, expected_start[date_str]))

            # 6-minute alignment & MLLW <-> NAVD88 (-5.28 ft) conversion
            navd_vals = [float(r["tide_navd88_ft"]) for r in tides]
            mllw_vals = [float(r["tide_mllw_ft"]) for r in tides]
            for i, (t_row, navd, mllw) in enumerate(zip(tides, navd_vals, mllw_vals)):
                self.assertEqual(int(t_row["second_offset"]), i * 360)
                self.assertAlmostEqual(navd + 5.28, mllw, places=3)

            for idx, target_mllw in zip((0, 43200, 86400), mllw_checks):
                self.assertAlmostEqual(sample_tide(navd_vals, idx) + 5.28, target_mllw, places=3)

            # Hourly :56 minute alignment (second_offset = i * 3600 - 240)
            for i, w_row in enumerate(wx):
                self.assertEqual(int(w_row["second_offset"]), i * 3600 - 240)

            # Gap test: removing report #1 (3360s) leaves a gap at [3360, 6960) without extrapolating
            gapped_wx = [r for idx, r in enumerate(wx) if idx != 1]
            self.assertIsNotNone(active_weather_report(gapped_wx, 3359))
            self.assertIsNone(active_weather_report(gapped_wx, 3360))
            self.assertIsNone(active_weather_report(gapped_wx, 6959))
            self.assertEqual(int(active_weather_report(gapped_wx, 6960)["second_offset"]), 6960)

        # July 21:56 UTC missing wind direction must remain blank/null rather than coerced
        july_missing = [
            r for r in rows
            if r["date"] == "2024-07-15"
            and r["record_kind"] == "weather_observation"
            and int(r["second_offset"]) == 64560
        ]
        self.assertEqual(len(july_missing), 1)
        self.assertEqual(july_missing[0]["wind_dir_deg"], "")
        self.assertEqual(july_missing[0]["wind_speed_kt"], "6")

    def test_shoreline_geojson_years_and_gaps(self):
        fc = json.loads((DATA_DIR / "long_point_shoreline.geojson").read_text(encoding="utf-8"))
        self.assertEqual(fc["type"], "FeatureCollection")
        years = sorted({f["properties"]["survey_year"] for f in fc["features"]})
        self.assertEqual(years, [1933, 1994, 2018])
        self.assertEqual(len(fc["features"]), 11)
        for feat in fc["features"]:
            self.assertEqual(feat["geometry"]["type"], "LineString")
            self.assertTrue(len(feat["geometry"]["coordinates"]) >= 2)
            self.assertTrue(feat["properties"]["planning_only"])


if __name__ == "__main__":
    unittest.main()
