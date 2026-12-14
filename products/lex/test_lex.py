"""Verification tests for the lex survey products (#10)."""

import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class LexProductTests(unittest.TestCase):
    def test_collections_hashes_pages_and_missing_effective_dates(self):
        data_path = ROOT / "data" / "reader-structure.json"
        record = json.loads(
            (ROOT / "records" / "law.reader-structure" / "2026-12-14.1.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            hashlib.sha256(data_path.read_bytes()).hexdigest(),
            record["distribution"]["sha256"],
        )
        self.assertEqual(record["consumers"], ["lex"])

        rows = json.loads(data_path.read_text(encoding="utf-8"))
        collections = {r["collection_code"]: r for r in rows if r["record_kind"] == "collection"}
        self.assertEqual(set(collections), {"g", "z", "h", "p"})

        expected_pages = {"g": 102, "z": 138, "h": 55, "p": 58}
        expected_hashes = {
            "g": "29f8de9892c7fd74345a72adaa50a92ab049eba421e759b819f2ffda418423f2",
            "z": "2951ba5cc166c937a8ba69e70d8a578f6e3257b1a1e165bd49a23bd7857e14a5",
            "h": "c7ddc09618c10a1f75d1f8e6cac261c4be701e9d91d14dcec920358b74857c64",
            "p": "d3f1302c7392730492d50ca03f9b0ef5558c345c8dd7963f63d1462db2d82408",
        }
        expected_ids = {"g": 1274, "z": 1821, "h": 604, "p": 1099}

        self.assertEqual(sum(collections[c]["page_count"] for c in expected_pages), 353)
        for code, pages in expected_pages.items():
            row = collections[code]
            self.assertEqual(row["page_count"], pages)
            self.assertEqual(row["pdf_sha256"], expected_hashes[code])
            self.assertEqual(row["block_id_count"], expected_ids[code])
            self.assertIsNone(row["effective_date"])
            self.assertEqual(row["effective_date_status"], "unverified")

    def test_deep_link_samples_reuse_cover_revisions(self):
        rows = json.loads((ROOT / "data" / "reader-structure.json").read_text(encoding="utf-8"))
        collections = {r["collection_code"]: r for r in rows if r["record_kind"] == "collection"}
        samples = [r for r in rows if r["record_kind"] == "deep_link_sample"]
        self.assertGreaterEqual(len(samples), 4)

        for s in samples:
            col = collections[s["collection_code"]]
            self.assertEqual(s["pdf_sha256"], col["pdf_sha256"])
            self.assertEqual(s["cover_revision"], col["cover_revision"])
            self.assertEqual(s["lean_source_id"], col["lean_source_id"])
            self.assertIsNone(s["effective_date"])
            self.assertGreaterEqual(s["page_number"], 1)
            self.assertLessEqual(s["page_number"], col["page_count"])
            self.assertEqual(
                s["fragment_hash"],
                f"#code/{s['cover_revision']}/{s['collection_code']}/{s['provision_id']}",
            )


if __name__ == "__main__":
    unittest.main()
