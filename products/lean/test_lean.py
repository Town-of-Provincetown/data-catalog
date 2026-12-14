"""Verification tests for the lean survey products (#9)."""

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _state_possession(total_count: int, undersized_count: int) -> bool:
    return 20 * undersized_count <= total_count


def _combined_strict(total_count: int, undersized_count: int) -> bool:
    return _state_possession(total_count, undersized_count) and undersized_count == 0


def _combined_tolerance(total_count: int, undersized_count: int) -> bool:
    return _state_possession(total_count, undersized_count)


class LeanProductTests(unittest.TestCase):
    def test_source_editions_checksums_and_effective_dates(self):
        path = ROOT / "data" / "source-editions.json"
        record = json.loads(
            (ROOT / "records" / "law.source-editions" / "2026-12-14.1.json").read_text(encoding="utf-8")
        )
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(digest, record["distribution"]["sha256"])

        rows = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 9)
        pilot_rows = [r for r in rows if r["source_group"] == "pilot-sources"]
        reg_rows = [r for r in rows if r["source_group"] == "regulations-source"]
        self.assertEqual(len(pilot_rows), 5)
        self.assertEqual(len(reg_rows), 4)

        by_file = {r["filename"]: r for r in rows}
        self.assertEqual(
            by_file["sources/Bylaws.pdf"]["sha256"],
            by_file["regulations_source/general-by-laws-2026-10-05.pdf"]["sha256"],
        )
        self.assertEqual(by_file["regulations_source/general-by-laws-2026-10-05.pdf"]["page_count"], 102)
        self.assertEqual(by_file["regulations_source/parking-and-traffic-2026-11-09.pdf"]["page_count"], 58)
        self.assertEqual(by_file["regulations_source/pier-mooring-and-harbor-2022-05-09.pdf"]["page_count"], 55)
        self.assertEqual(by_file["regulations_source/zoning-by-law-2026-06-30.pdf"]["page_count"], 138)
        self.assertEqual(by_file["sources/322CMR6.pdf"]["page_count"], 94)
        self.assertEqual(by_file["sources/Recreation.pdf"]["page_count"], 2)

        for r in rows:
            self.assertEqual(len(r["sha256"]), 64)
            self.assertIsNone(r["effective_date"])
            self.assertEqual(r["effective_date_status"], "unverified")
            self.assertEqual(r["redistribution_status"], "unconfirmed-reference-only")

    def test_shellfish_cases_match_verification_txt_and_preserve_readings(self):
        path = ROOT / "data" / "shellfish-cases.json"
        record = json.loads(
            (ROOT / "records" / "demo.shellfish-cases" / "2026-12-14.1.json").read_text(encoding="utf-8")
        )
        self.assertTrue(record["synthetic"])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), record["distribution"]["sha256"])

        cases = json.loads(path.read_text(encoding="utf-8"))
        eval_rows = [c for c in cases if c["in_verification_txt"]]
        self.assertEqual(len(eval_rows), 3)

        expected_tuples = [
            (19, 1, False, False, False),
            (20, 1, True, False, True),
            (10, 0, True, True, True),
        ]
        actual_tuples = []
        for row in eval_rows:
            n, s = row["total_count"], row["undersized_count"]
            self.assertEqual(row["state_possession_pass"], _state_possession(n, s))
            self.assertEqual(row["combined_strict_pass"], _combined_strict(n, s))
            self.assertEqual(row["combined_tolerance_pass"], _combined_tolerance(n, s))
            self.assertEqual(
                row["readings_differ"],
                row["combined_strict_pass"] != row["combined_tolerance_pass"],
            )
            self.assertEqual(row["legal_conclusion"], "undetermined")
            actual_tuples.append(
                (
                    n,
                    s,
                    row["state_possession_pass"],
                    row["combined_strict_pass"],
                    row["combined_tolerance_pass"],
                )
            )
        self.assertEqual(actual_tuples, expected_tuples)

        # Verify belowTwenty theorem equivalence and container non-pooling
        for total_n in range(1, 20):
            for small_s in range(0, total_n + 1):
                self.assertEqual(
                    _combined_strict(total_n, small_s),
                    _combined_tolerance(total_n, small_s),
                )
        self.assertFalse(_state_possession(10, 1) and _state_possession(10, 0))

    def test_shared_reference_records_keep_rights_explicit(self):
        town_ids = [
            "law.bylaws-general",
            "law.bylaws-zoning",
            "law.regs-harbor",
            "law.regs-parking",
        ]
        for rec_id in town_ids:
            rec = json.loads((ROOT / "records" / rec_id / "2026-12-14.1.json").read_text(encoding="utf-8"))
            self.assertEqual(rec["consumers"], ["lean", "lex"])
            self.assertEqual(rec["distribution"]["kind"], "reference")
            self.assertEqual(rec["rights"]["access"], "reference-only")
            self.assertEqual(rec["rights"]["redistribution"], "unknown")


if __name__ == "__main__":
    unittest.main()
