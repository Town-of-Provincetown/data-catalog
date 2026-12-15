import json
from pathlib import Path
import shutil
import tempfile
import unittest

from forecast.snapshot import restore, stage, verify

ROOT = Path(__file__).resolve().parents[2]


class ForecastSnapshotTests(unittest.TestCase):
    def test_restore_and_reject_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = ROOT / "browser/data"
            bundle = Path(tmp) / "bundle"
            target = Path(tmp) / "data"
            stage(data, bundle)
            shutil.copytree(data / "forecasts", target / "forecasts")
            (target / "forecasts/index.json").write_text(json.dumps({
                "datasets": dict.fromkeys(verify(data / "forecasts"))
            }))
            restore(bundle, target)
            self.assertEqual((target / "forecasts/index.json").read_bytes(),
                             (data / "forecasts/index.json").read_bytes())
            next((bundle / "forecasts/runs").glob("*/*/manifest.json")).write_text("{}")
            with self.assertRaises(ValueError):
                restore(bundle, target)
            self.assertEqual(len(verify(target / "forecasts")), 11)

    def test_only_the_verified_release_can_write_pages(self):
        for name in ("catalog-health", "forecast-refresh", "forecast-monitor"):
            workflow = (ROOT / ".github/workflows" / (name + ".yml")).read_text()
            self.assertNotIn("pages: write", workflow)
            self.assertNotIn("actions/deploy-pages", workflow)
            self.assertIn("actions/upload-artifact", workflow)
        release = (ROOT / ".github/workflows/catalog-pages.yml").read_text()
        self.assertIn("needs: [preview, approve]", release)
        self.assertIn("name: catalog-production", release)
        publisher = (ROOT / "scripts/catalog-pages.sh").read_text()
        self.assertLess(publisher.index("capture prior"), publisher.index("cp -R prior preview"))
        self.assertIn("verify preview", publisher)
