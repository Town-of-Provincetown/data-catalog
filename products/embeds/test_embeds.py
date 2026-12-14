"""Verification tests for the embeds (#12) catalog survey."""

import csv
import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EMBEDS_DIR = ROOT / "products" / "embeds"
INV_DIR = ROOT / "inventory" / "embeds"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class EmbedsCatalogTests(unittest.TestCase):
    def test_record_and_manifest(self):
        manifest = load_json(INV_DIR / "dependencies.json")
        self.assertEqual(manifest["consumer"], "embeds")
        reads = {(r["id"], r["edition"]) for r in manifest["reads"]}
        self.assertIn(("water.station-pvhm3", "2026-12-14.1"), reads)
        self.assertIn(("views.waterfront", "2026-12-14.1"), reads)
        self.assertIn(("views.harbor", "2026-12-14.1"), reads)

        rec = load_json(EMBEDS_DIR / "records" / "views.harbor" / "2026-12-14.1.json")
        self.assertEqual(rec["owner"], "embeds")
        self.assertEqual(rec["consumers"], ["embeds"])
        self.assertFalse(rec["synthetic"])
        artifact = EMBEDS_DIR / rec["distribution"]["path"]
        self.assertEqual(
            hashlib.sha256(artifact.read_bytes()).hexdigest(),
            rec["distribution"]["sha256"],
        )

    def test_routes_windy_rules_and_unlinked_tools(self):
        rec = load_json(EMBEDS_DIR / "records" / "views.harbor" / "2026-12-14.1.json")
        with (EMBEDS_DIR / rec["distribution"]["path"]).open(encoding="utf-8", newline="") as handle:
            rows = {row["surface_id"]: row for row in csv.DictReader(handle)}

        for row in rows.values():
            self.assertEqual(set(row.keys()), set(rec["rights"]["fields"]))

        # tools/index.html links only water-level/
        linked = {sid for sid, row in rows.items() if row["linked_from_root"] == "true"}
        self.assertEqual(linked, {"tools-index", "water-level-embed"})

        # Unlinked tools are explicitly cataloged
        for unlinked in ("wind-and-tide", "bid-manager", "lex-lean"):
            self.assertIn(unlinked, rows)
            self.assertEqual(rows[unlinked]["linked_from_root"], "false")

        # Windy widget vs API secret separation
        self.assertEqual(rows["windy-embed-widget"]["key_requirement"], "none")
        self.assertEqual(rows["windy-embed-widget"]["notion_supported"], "true")
        self.assertEqual(rows["windy-point-and-webcams-api"]["key_requirement"], "server-side secret only")
        self.assertEqual(rows["windy-plugins"]["embed_mechanism"], "windy-internal-only")

        # MacMillan waterfront share view
        self.assertIn("views.waterfront", rows["macmillan-waterfront-view"]["catalog_reads"])


if __name__ == "__main__":
    unittest.main()
