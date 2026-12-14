"""Verification tests for the bid (#8) catalog survey."""

import csv
import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BID_DIR = ROOT / "products" / "bid"
INV_DIR = ROOT / "inventory" / "bid"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class BidCatalogTests(unittest.TestCase):
    def test_records_and_manifest(self):
        manifest = load_json(INV_DIR / "dependencies.json")
        self.assertEqual(manifest["consumer"], "bid")
        reads = {(r["id"], r["edition"]) for r in manifest["reads"]}

        ref_rec = load_json(BID_DIR / "records" / "procurement.reference" / "2026-12-14.1.json")
        demo_rec = load_json(BID_DIR / "records" / "demo.bids" / "2026-12-14.1.json")

        self.assertEqual(ref_rec["consumers"], ["bid"])
        self.assertEqual(demo_rec["consumers"], ["bid"])
        self.assertFalse(ref_rec["synthetic"])
        self.assertTrue(demo_rec["synthetic"])
        self.assertIn(("procurement.reference", "2026-12-14.1"), reads)
        self.assertIn(("demo.bids", "2026-12-14.1"), reads)

        for rec in (ref_rec, demo_rec):
            artifact = BID_DIR / rec["distribution"]["path"]
            self.assertEqual(
                hashlib.sha256(artifact.read_bytes()).hexdigest(),
                rec["distribution"]["sha256"],
            )

    def test_vocabulary_and_demo_alignment(self):
        ref_rec = load_json(BID_DIR / "records" / "procurement.reference" / "2026-12-14.1.json")
        demo_rec = load_json(BID_DIR / "records" / "demo.bids" / "2026-12-14.1.json")

        with (BID_DIR / ref_rec["distribution"]["path"]).open(encoding="utf-8", newline="") as handle:
            ref_rows = list(csv.DictReader(handle))
        by_group = {}
        for row in ref_rows:
            self.assertEqual(set(row.keys()), set(ref_rec["rights"]["fields"]))
            by_group.setdefault(row["vocabulary_group"], set()).add(row["code"])

        self.assertEqual(by_group["BidStatus"], {"draft", "open", "closed"})
        self.assertEqual(by_group["ParticipationStatus"], {"invited", "interested", "withdrawn"})
        self.assertEqual(
            by_group["RequirementCategory"], {"Technical", "Compliance", "Schedule", "Pricing"}
        )

        with (BID_DIR / demo_rec["distribution"]["path"]).open(encoding="utf-8", newline="") as handle:
            demo_rows = list(csv.DictReader(handle))
        self.assertGreaterEqual(len(demo_rows), 5)
        for row in demo_rows:
            self.assertEqual(set(row.keys()), set(demo_rec["rights"]["fields"]))
            self.assertIn(row["bid_status"], by_group["BidStatus"])
            self.assertIn(row["requirement_category"], by_group["RequirementCategory"])
            self.assertEqual(row["synthetic"], "true")

    def test_no_emails_or_local_storage_state_in_artifacts(self):
        email_re = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.I)
        for path in (BID_DIR / "data").iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(email_re.search(text))
            self.assertNotIn("ptown_bid_manager", text)
            self.assertNotIn("localStorage", text)


if __name__ == "__main__":
    unittest.main()
