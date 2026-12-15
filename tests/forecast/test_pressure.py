"""Tests for V3 operational MSLP forecasts (#122): units, 3h changes, wind run alignment, and raw GRIB2 parity."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from forecast.regions import CANONICAL_STATIONS
from forecast.timegrid import interpolate_at_cursor
from forecast.units import (
    HPA_TO_INHG,
    classify_pressure_trend,
    compute_pressure_change_3h,
    hpa_to_inhg,
    pa_to_hpa,
)
from forecast.validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

ROOT = Path(__file__).resolve().parents[2]
FORECASTS_ROOT = ROOT / "browser" / "data" / "forecasts"
MODEL_IDS = ("gfs", "hrrr", "ecmwf-ifs", "dwd-icon")


class PressureForecastTests(unittest.TestCase):
    def test_units_inhg_conversion_and_3h_change_edge_cases(self) -> None:
        # 101325 Pa = 1013.25 hPa = 29.921 inHg
        hpa = pa_to_hpa(101325.0)
        self.assertEqual(hpa, 1013.25)
        self.assertEqual(hpa_to_inhg(hpa), round(1013.25 * HPA_TO_INHG, 3))
        self.assertEqual(hpa_to_inhg(hpa), 29.921)

        self.assertEqual(classify_pressure_trend(1.2), "rising")
        self.assertEqual(classify_pressure_trend(-1.2), "falling")
        self.assertEqual(classify_pressure_trend(0.4), "steady")
        self.assertEqual(classify_pressure_trend(-0.5), "steady")
        self.assertEqual(classify_pressure_trend(None), "unavailable")

        run_a = "2026-12-14T18:00:00Z"
        run_b = "2026-12-14T12:00:00Z"
        points = {
            "2026-12-14T18:00:00Z": {"mslp_hpa": 1016.0, "run_time": run_a},
            "2026-12-14T21:00:00Z": {"mslp_hpa": 1012.0, "run_time": run_a},
            "2026-12-15T00:00:00Z": {"mslp_hpa": 1012.3, "run_time": run_a},
            "2026-12-15T03:00:00Z": {"mslp_hpa": 1014.5, "run_time": run_a},
            "2026-12-15T06:00:00Z": {"mslp_hpa": 1018.0, "run_time": run_b},
        }
        # +0h missing history
        c0 = compute_pressure_change_3h(points, "2026-12-14T18:00:00Z", expected_run_time=run_a)
        self.assertFalse(c0["available"])
        self.assertEqual(c0["reason"], "missing_history")
        self.assertEqual(c0["trend"], "unavailable")

        # Falling pressure (-4.0 hPa)
        c1 = compute_pressure_change_3h(points, "2026-12-14T21:00:00Z", expected_run_time=run_a)
        self.assertTrue(c1["available"])
        self.assertEqual(c1["delta_3h_hpa"], -4.0)
        self.assertLess(c1["delta_3h_inhg"], 0.0)
        self.assertEqual(c1["trend"], "falling")

        # Steady pressure (+0.3 hPa)
        c2 = compute_pressure_change_3h(points, "2026-12-15T00:00:00Z", expected_run_time=run_a)
        self.assertTrue(c2["available"])
        self.assertEqual(c2["trend"], "steady")

        # Rising pressure (+2.2 hPa)
        c3 = compute_pressure_change_3h(points, "2026-12-15T03:00:00Z", expected_run_time=run_a)
        self.assertTrue(c3["available"])
        self.assertGreater(c3["delta_3h_hpa"], 0.5)
        self.assertGreater(c3["delta_3h_inhg"], 0.0)
        self.assertEqual(c3["trend"], "rising")

        # Incompatible run rejected
        c_bad = compute_pressure_change_3h(points, "2026-12-15T06:00:00Z", expected_run_time=run_a)
        self.assertFalse(c_bad["available"])
        self.assertEqual(c_bad["reason"], "incompatible_run")

    def test_catalog_records_and_wind_aligned_pressure_runs(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        validate_catalog_index(idx)

        for model_id in MODEL_IDS:
            ds = f"forecast.pressure.{model_id}"
            wind_ds = f"forecast.wind.{model_id}"
            rec_path = ROOT / "products" / "weather" / "records" / ds / "2026-12-15.1.json"
            self.assertTrue(rec_path.is_file(), f"Missing catalog record {rec_path}")
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            self.assertEqual(rec["id"], ds)
            self.assertEqual(rec["status"], "approved")
            self.assertFalse(rec["synthetic"])
            self.assertEqual(rec["time"]["meaning"], "forecast")

            self.assertIn(ds, idx["datasets"])
            self.assertIn(wind_ds, idx["datasets"])
            p_entry = idx["datasets"][ds]
            w_entry = idx["datasets"][wind_ds]
            self.assertEqual(p_entry["current_run"], w_entry["current_run"])
            self.assertEqual(p_entry["run_time"], w_entry["run_time"])
            self.assertFalse(p_entry["synthetic"])
            self.assertEqual(p_entry["data_kind"], "forecast")

            p_manifest_path = FORECASTS_ROOT / p_entry["manifest_path"]
            p_run_dir = p_manifest_path.parent
            verify_run_checksums(p_run_dir)
            p_manifest = json.loads(p_manifest_path.read_text(encoding="utf-8"))
            validate_manifest(p_manifest)
            self.assertEqual(p_manifest["conventions"]["pressure_type"], "mean_sea_level_pressure")
            self.assertTrue(p_manifest["conventions"]["distinct_from_surface_pressure"])

            for reg, sub_info in p_manifest["subsets"].items():
                subset = json.loads((p_run_dir / sub_info["path"]).read_text(encoding="utf-8"))
                validate_subset(subset, p_manifest)
                self.assertEqual(subset["fields"], ["mslp_hpa", "mslp_inhg", "delta_3h_hpa", "delta_3h_inhg", "trend"])
                pier = subset["stations"]["macmillan_pier"]
                self.assertTrue(pier["in_coverage"])
                self.assertEqual(pier["series"][0]["change_reason"], "missing_history")
                self.assertIsNone(pier["series"][0]["delta_3h_hpa"])
                self.assertIsNotNone(pier["series"][1]["delta_3h_hpa"])
                self.assertIsNotNone(pier["series"][1]["delta_3h_inhg"])
                self.assertIn(pier["series"][1]["trend"], ("rising", "falling", "steady"))

            # Verify 15-min pressure interpolation works across native 3h steps
            ccb = json.loads((p_run_dir / p_manifest["subsets"]["cape-cod-bay"]["path"]).read_text(encoding="utf-8"))
            pier_s = ccb["stations"]["macmillan_pier"]["series"]
            from datetime import datetime, timedelta
            dt_mid = datetime.fromisoformat(ccb["valid_times"][2].replace("Z", "+00:00")) + timedelta(minutes=45)
            interp = interpolate_at_cursor(
                ccb["valid_times"],
                pier_s,
                dt_mid.strftime("%Y-%m-%dT%H:%M:%SZ"),
                kind="pressure",
                native_step_seconds=ccb["native_step_seconds"],
            )
            self.assertTrue(interp["available"])
            self.assertTrue(interp["interpolated"])
            self.assertIsNotNone(interp["value"]["mslp_hpa"])
            self.assertIsNotNone(interp["value"]["delta_3h_hpa"])

    def test_hrrr_coverage_gap_and_water_records_untouched(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        hrrr_entry = idx["datasets"]["forecast.pressure.hrrr"]
        hrrr_manifest_path = FORECASTS_ROOT / hrrr_entry["manifest_path"]
        hrrr_manifest = json.loads(hrrr_manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(hrrr_manifest["coverage"]["harbor"]["status"], "full")
        self.assertEqual(hrrr_manifest["coverage"]["north-atlantic"]["status"], "partial")

        na_sub = json.loads(
            (hrrr_manifest_path.parent / hrrr_manifest["subsets"]["north-atlantic"]["path"]).read_text(encoding="utf-8")
        )
        east_st = na_sub["stations"]["east_north_atlantic"]
        self.assertFalse(east_st["in_coverage"])
        self.assertEqual(east_st["status"], "outside_coverage")
        self.assertEqual(east_st["series"], [])

        # Ensure original PVHM3 records remain unchanged and independent
        water_obs = json.loads((ROOT / "products" / "water" / "records" / "water.observed" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        water_fc = json.loads((ROOT / "products" / "water" / "records" / "water.forecast" / "2026-12-14.1.json").read_text(encoding="utf-8"))
        self.assertEqual(water_obs["id"], "water.observed")
        self.assertEqual(water_fc["id"], "water.forecast")

    def test_moving_pressure_system_verification_ledger(self) -> None:
        ver_path = ROOT / "docs" / "forecast" / "verification" / "pressure-verification.json"
        self.assertTrue(ver_path.is_file(), f"Missing verification ledger {ver_path}")
        ver = json.loads(ver_path.read_text(encoding="utf-8"))
        for model_id in MODEL_IDS:
            ds = f"forecast.pressure.{model_id}"
            self.assertIn(ds, ver["models"])
            checks = ver["models"][ds]["checks"]
            self.assertGreaterEqual(len({c["valid_time"] for c in checks}), 4)
            for c in checks:
                if c["in_coverage"]:
                    self.assertLessEqual(abs(c["published_mslp_hpa"] - c["raw_mslp_hpa"]), 0.1)


if __name__ == "__main__":
    unittest.main()
