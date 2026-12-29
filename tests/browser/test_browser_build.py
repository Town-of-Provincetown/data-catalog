"""Tests for browser/build.py and UI accessibility/responsive/navigation contracts."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from browser.build import build_catalog_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_DIR = REPO_ROOT / "browser"


class BrowserBuildAndUiTests(unittest.TestCase):
    def test_every_drawing_matches_its_record(self) -> None:
        site = "https://town-of-provincetown.github.io/data-catalog/drawings/"
        registered = {}
        for path in REPO_ROOT.glob("products/*/records/drawings.*/*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            dist = record["distribution"]
            name = f"{record['id'].removeprefix('drawings.')}.{record['edition']}.pdf"
            self.assertEqual((dist["url"], dist["format"]), (site + name, "pdf"))
            registered[name] = dist["sha256"]
        stored = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (BROWSER_DIR / "drawings").iterdir()
        }
        self.assertTrue(stored)
        self.assertEqual(stored, registered)

    def test_build_bundle_counts_and_deferred_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            bundle = build_catalog_bundle(
                index_path=REPO_ROOT / "releases" / "v1" / "index.json",
                manifest_path=REPO_ROOT / "releases" / "v1" / "manifest.json",
                matrix_path=BROWSER_DIR / "data" / "matrix.json",
                ledger_path=REPO_ROOT / "migrations" / "v2" / "results" / "ledger.json",
                out_dir=out,
            )

            self.assertEqual(bundle["release_version"], "v1.0.0")
            self.assertEqual(bundle["canonical_edition"], "2026-12-14.1")
            counts = bundle["counts"]
            self.assertEqual(counts["logical_datasets"], 79)
            self.assertEqual(counts["editions"], 80)
            self.assertEqual(counts["approved"], 67)
            self.assertEqual(counts["candidate"], 11)
            self.assertEqual(counts["excluded"], 2)
            self.assertEqual(counts["tools_total"], 30)
            self.assertEqual(counts["tools_deferred"], 2)

            # Deferred & excluded preservation from #38
            deferred = bundle["deferred_and_exceptions"]
            deferred_names = {d["consumer"] for d in deferred["deferred_consumers"]}
            self.assertEqual(deferred_names, {"access", "mooring"})
            self.assertEqual(deferred["qgis_excluded_rows_count"], 14)

            # Bidirectional navigation data
            water_obs = next(r for r in bundle["records"] if r["id"] == "water.observed")
            self.assertIn("water", {b["consumer"] for b in water_obs["surveyed_bindings"]})
            water_tool = next(t for t in bundle["tools"] if t["consumer"] == "water")
            self.assertIn("water.observed", {i["target_id"] for i in water_tool["inputs"]})

            # Fallback health.json and ledger.json created
            self.assertTrue((out / "catalog.json").exists())
            self.assertTrue((out / "health.json").exists())
            self.assertTrue((out / "ledger.json").exists())
            ledger = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
            self.assertIsInstance(ledger["available"], bool)

    def test_ui_html_css_js_contracts(self) -> None:
        html = (BROWSER_DIR / "index.html").read_text(encoding="utf-8")
        css = (BROWSER_DIR / "styles.css").read_text(encoding="utf-8")
        js = (BROWSER_DIR / "app.js").read_text(encoding="utf-8")
        readme = (BROWSER_DIR / "README.md").read_text(encoding="utf-8")

        # Accessibility & keyboard navigation
        for token in ('role="tablist"', 'role="tab"', 'role="listbox"', 'role="region"', 'tabindex="-1"'):
            self.assertIn(token, html)
        for filter_id in ("filter-domain", "filter-provider", "filter-tool", "filter-status", "filter-health"):
            self.assertIn(filter_id, html)

        # Responsive breakpoints
        self.assertIn("@media (max-width: 960px)", css)
        self.assertIn("@media (max-width: 560px)", css)

        # JS behaviors: keyboard, unknown markers, adoption distinction, graceful degradation
        for token in ("ArrowDown", "ArrowUp", "Escape", "Unknown", "Verified adoption", "Surveyed", "healthFailed"):
            self.assertIn(token, js)

        # README documentation
        self.assertIn("https://town-of-provincetown.github.io/data-catalog/", readme)
        self.assertIn("Rollback", readme)


if __name__ == "__main__":
    unittest.main()
