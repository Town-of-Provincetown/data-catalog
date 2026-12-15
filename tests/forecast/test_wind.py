"""Tests for V3 operational wind forecasts (#120): units, conventions, calm/wraparound, HRRR gaps, and parity."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from forecast.regions import CANONICAL_STATIONS
from forecast.timegrid import interpolate_at_cursor
from forecast.units import MS_TO_KT, uv_to_wind
from forecast.validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

ROOT = Path(__file__).resolve().parents[2]
FORECASTS_ROOT = ROOT / "browser" / "data" / "forecasts"
WIND_DATASETS = (
    "forecast.wind.gfs",
    "forecast.wind.hrrr",
    "forecast.wind.ecmwf-ifs",
    "forecast.wind.dwd-icon",
)


class WindForecastTests(unittest.TestCase):
    def test_catalog_records_and_published_wind_runs(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        validate_catalog_index(idx)

        for ds in WIND_DATASETS:
            rec_path = ROOT / "products" / "weather" / "records" / ds / "2026-12-15.1.json"
            self.assertTrue(rec_path.is_file(), f"Missing catalog record {rec_path}")
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            self.assertEqual(rec["id"], ds)
            self.assertEqual(rec["status"], "approved")
            self.assertFalse(rec["synthetic"])
            self.assertEqual(rec["time"]["meaning"], "forecast")

            self.assertIn(ds, idx["datasets"], f"Dataset {ds} not published in forecasts index")
            entry = idx["datasets"][ds]
            self.assertFalse(entry["synthetic"])
            self.assertEqual(entry["data_kind"], "forecast")

            manifest_path = FORECASTS_ROOT / entry["manifest_path"]
            run_dir = manifest_path.parent
            verify_run_checksums(run_dir)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            validate_manifest(manifest)

            for reg, sub_info in manifest["subsets"].items():
                subset = json.loads((run_dir / sub_info["path"]).read_text(encoding="utf-8"))
                validate_subset(subset, manifest)
                # Separate sustained wind, gusts, and KPVC station observations
                self.assertIn("wind_speed_kt", subset["fields"])
                self.assertIn("wind_gust_kt", subset["fields"])
                self.assertNotEqual(subset["dataset"], "wind.observed")
                self.assertFalse(subset["synthetic"])

    def test_calm_wind_cardinals_and_wraparound(self) -> None:
        # Calm threshold (< 0.05 m/s) returns calm=True and None direction
        calm = uv_to_wind(0.01, -0.02)
        self.assertTrue(calm["calm"])
        self.assertIsNone(calm["wind_from_deg"])
        self.assertIsNone(calm["wind_toward_deg"])

        # Cardinal conventions: North wind blows FROM 0 toward 180 (u=0, v=-10)
        north = uv_to_wind(0.0, -10.0)
        self.assertEqual(north["wind_from_deg"], 0.0)
        self.assertEqual(north["wind_toward_deg"], 180.0)
        self.assertAlmostEqual(north["wind_speed_kt"], 10.0 * MS_TO_KT, places=2)

        # East wind blows FROM 90 toward 270 (u=-10, v=0)
        east = uv_to_wind(-10.0, 0.0)
        self.assertEqual(east["wind_from_deg"], 90.0)
        self.assertEqual(east["wind_toward_deg"], 270.0)

        # Wraparound interpolation 359 deg -> 1 deg passes through 0 deg, never 180 deg
        times = ["2026-12-14T18:00:00Z", "2026-12-14T21:00:00Z"]
        # 359 deg: u = -10*sin(359)=+0.1745, v = -10*cos(359)=-9.9985
        # 1 deg:   u = -10*sin(1)=-0.1745,   v = -10*cos(1)=-9.9985
        series = [
            uv_to_wind(0.174524, -9.998477) | {"wind_gust_kt": 22.0},
            uv_to_wind(-0.174524, -9.998477) | {"wind_gust_kt": 24.0},
        ]
        mid = interpolate_at_cursor(times, series, "2026-12-14T19:30:00Z", kind="wind_vector", native_step_seconds=10800)
        self.assertTrue(mid["available"])
        self.assertEqual(mid["value"]["wind_from_deg"], 0.0)
        self.assertEqual(mid["value"]["wind_toward_deg"], 180.0)

    def test_hrrr_outside_coverage_explicit_gap_and_no_substitution(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        hrrr_entry = idx["datasets"]["forecast.wind.hrrr"]
        hrrr_manifest = json.loads((FORECASTS_ROOT / hrrr_entry["manifest_path"]).read_text(encoding="utf-8"))
        self.assertEqual(hrrr_manifest["coverage"]["harbor"]["status"], "full")
        self.assertEqual(hrrr_manifest["coverage"]["north-atlantic"]["status"], "partial")
        self.assertGreater(hrrr_manifest["coverage"]["north-atlantic"]["masked_or_gap_points"], 0)
        self.assertTrue(hrrr_manifest["coverage"]["north-atlantic"]["gaps"])

        na_subset = json.loads(
            (FORECASTS_ROOT / hrrr_entry["manifest_path"]).parent.joinpath("wind/north-atlantic.json").read_text(encoding="utf-8")
        )
        east_atl = na_subset["stations"]["east_north_atlantic"]
        self.assertFalse(east_atl["in_coverage"])
        self.assertEqual(east_atl["status"], "outside_coverage")
        self.assertEqual(east_atl["series"], [])

        # Confirm grid point closest to (-50, 40) is explicitly null in HRRR while non-null in GFS
        lons = na_subset["grid"]["longitudes"]
        lats = na_subset["grid"]["latitudes"]
        i_lon = lons.index(-50.0)
        i_lat = lats.index(40.0)
        pt_idx = i_lat * len(lons) + i_lon
        self.assertIsNone(na_subset["data"]["wind_speed_kt"][0][pt_idx])

        gfs_entry = idx["datasets"]["forecast.wind.gfs"]
        gfs_na = json.loads(
            (FORECASTS_ROOT / gfs_entry["manifest_path"]).parent.joinpath("wind/north-atlantic.json").read_text(encoding="utf-8")
        )
        self.assertIsNotNone(gfs_na["data"]["wind_speed_kt"][0][pt_idx])

    def test_provider_sample_verification_ledger(self) -> None:
        ver_path = ROOT / "docs" / "forecast" / "verification" / "wind-verification.json"
        self.assertTrue(ver_path.is_file(), "Missing wind verification artifact")
        ver = json.loads(ver_path.read_text(encoding="utf-8"))
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))

        for ds in WIND_DATASETS:
            self.assertIn(ds, ver["models"])
            entry = ver["models"][ds]
            self.assertEqual(entry["run_id"], idx["datasets"][ds]["current_run"])
            run_dir = (FORECASTS_ROOT / idx["datasets"][ds]["manifest_path"]).parent
            for check in entry["checks"]:
                subset = json.loads((run_dir / "wind" / f"{check['region']}.json").read_text(encoding="utf-8"))
                t_idx = subset["valid_times"].index(check["valid_time"])
                station = subset["stations"][check["station"]]
                if not check["in_coverage"]:
                    self.assertFalse(station["in_coverage"])
                    continue
                pub_val = station["series"][t_idx]
                self.assertAlmostEqual(pub_val["wind_speed_kt"], check["raw_wind_speed_kt"], delta=0.15)
                if check.get("raw_wind_from_deg") is not None and pub_val.get("wind_from_deg") is not None:
                    diff = abs(pub_val["wind_from_deg"] - check["raw_wind_from_deg"])
                    diff = min(diff, 360.0 - diff)
                    self.assertLessEqual(diff, 1.0)


if __name__ == "__main__":
    unittest.main()
