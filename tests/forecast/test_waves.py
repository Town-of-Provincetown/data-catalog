"""Tests for V3 operational wave and swell forecasts (#121): units, partitions, land mask, limits, and parity."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from forecast.units import M_TO_FT, m_to_ft
from forecast.validator import validate_catalog_index, validate_manifest, validate_subset, verify_run_checksums

ROOT = Path(__file__).resolve().parents[2]
FORECASTS_ROOT = ROOT / "browser" / "data" / "forecasts"
WAVE_DATASETS = (
    "forecast.waves.gfswave",
    "forecast.waves.ecmwf-wam",
    "forecast.waves.dwd-gwam",
)


class WaveForecastTests(unittest.TestCase):
    def test_catalog_records_and_published_wave_runs(self) -> None:
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))
        validate_catalog_index(idx)

        for ds in WAVE_DATASETS:
            rec_path = ROOT / "products" / "weather" / "records" / ds / "2026-12-15.1.json"
            self.assertTrue(rec_path.is_file(), f"Missing catalog record {rec_path}")
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            self.assertEqual(rec["status"], "approved")
            self.assertFalse(rec["synthetic"])
            self.assertEqual(rec["time"]["meaning"], "forecast")

            self.assertIn(ds, idx["datasets"], f"Dataset {ds} not published in forecasts index")
            entry = idx["datasets"][ds]
            self.assertFalse(entry["synthetic"])
            self.assertEqual(entry["layer"], "waves")

            manifest_path = FORECASTS_ROOT / entry["manifest_path"]
            run_dir = manifest_path.parent
            verify_run_checksums(run_dir)
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            validate_manifest(manifest)

            # Required conventions & breakwater shelter / tide separation limits
            conv = manifest["conventions"]
            self.assertTrue(conv["period_measure"])
            self.assertEqual(conv["bearing_convention"], "meteorological_from_true_north")
            self.assertIn("breakwater", conv["coastal_shelter_limitation"].lower())
            self.assertIn("never add", conv["tide_surge_separation"].lower())

            for _, sub_info in manifest["subsets"].items():
                subset = json.loads((run_dir / sub_info["path"]).read_text(encoding="utf-8"))
                validate_subset(subset, manifest)
                self.assertIsNone(subset["missing_value"])

    def test_units_partitions_and_land_masking(self) -> None:
        self.assertAlmostEqual(m_to_ft(1.0), round(M_TO_FT, 2), places=2)
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))

        # Check partition availability & explicit nulls for ECMWF WAM vs GFS-Wave & GWAM
        for ds, expect_partitions in (
            ("forecast.waves.gfswave", True),
            ("forecast.waves.dwd-gwam", True),
            ("forecast.waves.ecmwf-wam", False),
        ):
            run_dir = (FORECASTS_ROOT / idx["datasets"][ds]["manifest_path"]).parent
            ne = json.loads((run_dir / "waves" / "new-england.json").read_text(encoding="utf-8"))

            # Inland New England (-71.50, 42.50) must be masked_land (not 0 ft!) in every model
            inland = ne["stations"]["inland_new_england"]
            self.assertFalse(inland["in_coverage"])
            self.assertEqual(inland["status"], "masked_land")
            self.assertEqual(inland["series"], [])

            if ds == "forecast.waves.gfswave":
                ccb = json.loads((run_dir / "waves" / "cape-cod-bay.json").read_text(encoding="utf-8"))
                self.assertEqual(ccb["stations"]["inland_cape_cod"]["status"], "masked_land")

            # Offshore Gulf of Maine must be valid ocean cell with m->ft and from/toward parity
            gom = ne["stations"]["offshore_gulf_of_maine"]
            self.assertTrue(gom["in_coverage"])
            self.assertEqual(gom["status"], "available")
            sample = gom["series"][2]  # +6h
            self.assertAlmostEqual(sample["wave_height_ft"], round(sample["wave_height_m"] * M_TO_FT, 2), delta=0.05)
            if sample["wave_from_deg"] is not None:
                self.assertAlmostEqual((sample["wave_from_deg"] + 180.0) % 360.0, sample["wave_toward_deg"], delta=0.15)
            if expect_partitions:
                self.assertTrue(any(s.get("wind_waves") is not None for s in gom["series"]))
                self.assertTrue(any(s.get("swell") is not None for s in gom["series"]) or any(v is not None for row in ne["data"]["swell_height_ft"] for v in row))
            else:
                self.assertTrue(all(s.get("wind_waves") is None for s in gom["series"]))
                self.assertTrue(all(s.get("swell") is None for s in gom["series"]))

            # Land points inside New England grid must be masked as None
            self.assertGreater(ne["coverage"]["masked_or_gap_points"], 0)
            self.assertIn(None, ne["data"]["wave_height_ft"][0])

    def test_provider_sample_verification_ledger(self) -> None:
        ver_path = ROOT / "docs" / "forecast" / "verification" / "wave-verification.json"
        self.assertTrue(ver_path.is_file(), "Missing wave verification artifact")
        ver = json.loads(ver_path.read_text(encoding="utf-8"))
        idx = json.loads((FORECASTS_ROOT / "index.json").read_text(encoding="utf-8"))

        for ds in WAVE_DATASETS:
            self.assertIn(ds, ver["models"])
            entry = ver["models"][ds]
            self.assertEqual(entry["run_id"], idx["datasets"][ds]["current_run"])
            run_dir = (FORECASTS_ROOT / idx["datasets"][ds]["manifest_path"]).parent
            for check in entry["checks"]:
                subset = json.loads((run_dir / "waves" / f"{check['region']}.json").read_text(encoding="utf-8"))
                st = subset["stations"][check["station"]]
                if not check["in_coverage"]:
                    self.assertFalse(st["in_coverage"])
                    self.assertEqual(st["status"], check["expected_status"])
                    continue
                t_idx = subset["valid_times"].index(check["valid_time"])
                pub_val = st["series"][t_idx]
                self.assertAlmostEqual(pub_val["wave_height_ft"], check["raw_wave_height_ft"], delta=0.1)


if __name__ == "__main__":
    unittest.main()
