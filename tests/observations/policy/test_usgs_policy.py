"""Verification tests for the recorded USGS MacMillan Pier policy (#142)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from scripts.catalog.checks import PRIVATE

ROOT = Path(__file__).resolve().parents[3]
POLICY_JSON = ROOT / "policy" / "usgs-macmillan.json"
POLICY_MD = ROOT / "policy" / "usgs-macmillan.md"


class UsgsPolicyTests(unittest.TestCase):
    def test_policy_record_complete_and_excludes_mllw_thresholds(self) -> None:
        self.assertTrue(POLICY_JSON.is_file())
        self.assertTrue(POLICY_MD.is_file())

        policy = json.loads(POLICY_JSON.read_text(encoding="utf-8"))
        self.assertEqual(policy["schema_version"], 1)
        self.assertEqual(policy["issue"], 142)
        self.assertEqual(policy["status"], "approved")
        self.assertEqual(policy["revision"], "2026-12-27.1")
        self.assertEqual(policy["reviewer_role"], "Town of Provincetown Harbormaster")

        src = policy["source"]
        self.assertEqual(src["monitoring_location_id"], "USGS-420259070105600")
        self.assertEqual(src["time_series_id"], "5a8911f1ef0b473dbbb3e5f0ea5618b5")
        self.assertEqual(src["parameter_code"], "00065")
        self.assertEqual(src["statistic_id"], "00011")
        self.assertEqual(src["unit"], "ft")
        self.assertEqual(src["vertical_datum"], "NAVD88")
        self.assertEqual(src["gage_zero_altitude_ft_navd88"], 0.0)

        self.assertEqual(policy["retention"]["observations"], "indefinite")
        self.assertEqual(policy["retention"]["provider_revisions"], "indefinite")
        self.assertEqual(policy["retention"]["derived_summaries"], "indefinite")

        handling = policy["data_handling"]
        for key in ("provisional_data", "corrections", "withdrawals", "missing_intervals"):
            self.assertTrue(handling[key].strip())

        exclusions_text = " ".join(policy["exclusions"]).lower()
        self.assertIn("mllw", exclusions_text)
        self.assertIn("flood threshold", exclusions_text)

        conversion = policy["datum_conversion"]
        self.assertEqual(conversion["issue"], 273)
        self.assertEqual(conversion["offset_ft"], 5.462)
        self.assertIn(str(conversion["offset_ft"]), POLICY_MD.read_text(encoding="utf-8"))

        expected_products = {
            "water.station-usgs-macmillan",
            "water.observed-usgs-macmillan",
            "water.history-usgs-macmillan",
            "water.summary-usgs-macmillan",
        }
        self.assertEqual(set(policy["products"].keys()), expected_products)
        for pid, pmeta in policy["products"].items():
            self.assertEqual(pmeta["access"], "public", pid)
            self.assertEqual(pmeta["redistribution"], "permitted", pid)
            self.assertTrue(pmeta["approved_fields"], pid)

        self.assertTrue(policy["review_triggers"])

    def test_policy_files_contain_no_private_tokens(self) -> None:
        for path in (POLICY_JSON, POLICY_MD):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(PRIVATE.search(text), f"PRIVATE match in {path}")
            self.assertNotIn("\0", text)


if __name__ == "__main__":
    unittest.main()
