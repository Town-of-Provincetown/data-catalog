"""Deterministic offline unit tests for V2 migration closeout verification."""

from __future__ import annotations

import unittest

from migrations.v2.results.verify_closeout import verify_closeout


class CloseoutVerificationTests(unittest.TestCase):
    def test_closeout_ledger_immutability_and_control_cases(self) -> None:
        summary = verify_closeout(live=False)
        self.assertEqual(summary["consumers_verified"], 30)
        self.assertEqual(summary["reads_verified"], 137)
        self.assertEqual(summary["v1_checksums_verified"], 43)
        self.assertEqual(summary["baseline_checksums_verified"], 6)
        self.assertEqual(summary["live_urls_verified"], [])


if __name__ == "__main__":
    unittest.main()
