"""Verification tests for the design survey products (#11)."""

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class DesignProductTests(unittest.TestCase):
    def test_offline_deterministic_workshop_samples(self):
        data_path = ROOT / "data" / "workshop-examples.json"
        record = json.loads(
            (ROOT / "records" / "demo.workshop" / "2026-12-14.1.json").read_text(encoding="utf-8")
        )
        self.assertTrue(record["synthetic"])
        self.assertEqual(record["time"]["meaning"], "example")
        self.assertEqual(record["consumers"], ["design"])
        self.assertEqual(
            hashlib.sha256(data_path.read_bytes()).hexdigest(),
            record["distribution"]["sha256"],
        )

        rows = json.loads(data_path.read_text(encoding="utf-8"))
        domains = {r["study_domain"] for r in rows}
        self.assertEqual(domains, {"Water", "Land", "Services"})
        for row in rows:
            self.assertTrue(row["synthetic"])
            self.assertFalse(row["is_official_requirement"])

        water = [r for r in rows if r["study_domain"] == "Water"]
        self.assertEqual(len(water), 7)
        self.assertEqual([r["series_kind"] for r in water], ["Observed"] * 3 + ["Forecast"] * 4)
        for r in water:
            self.assertEqual(r["value_m"], round(r["value_ft"] * 0.3048, 2))

        land = [r for r in rows if r["study_domain"] == "Land"]
        self.assertEqual([r["label"] for r in land], ["Town landing", "Harbor office", "Ferry dock"])

        services = [r for r in rows if r["study_domain"] == "Services"]
        steps = [r for r in services if r["record_kind"] == "permit_step"]
        reqs = [r for r in services if r["record_kind"] == "permit_requirement"]
        self.assertEqual(len(steps), 3)
        self.assertEqual([r["label"] for r in reqs], ["Vehicle registration", "Proof of residency"])


if __name__ == "__main__":
    unittest.main()
