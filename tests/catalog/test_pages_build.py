"""Exercise the browser build used by Catalog Pages and Catalog Health Checks."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.catalog.data import ROOT


class PagesBuildTests(unittest.TestCase):
    def test_default_build_without_site_packages(self):
        with tempfile.TemporaryDirectory() as output:
            # Ignore PYTHONPATH and site-packages, even in the catalog CI environment.
            subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "browser.build", "--out-dir", output],
                cwd=ROOT,
                check=True,
            )
            catalog = json.loads((Path(output) / "catalog.json").read_text(encoding="utf-8"))
            self.assertTrue(catalog["records"])
            self.assertEqual(catalog["supplements"], [])
