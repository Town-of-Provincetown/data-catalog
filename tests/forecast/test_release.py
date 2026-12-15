import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
from scripts.release_catalog import check
from scripts.pages_snapshot import digest

class ReleaseTests(unittest.TestCase):
    def test_old_and_corrupt(self):
        with TemporaryDirectory() as tmp:
            site=Path(tmp)/'site'
            shutil.copytree('browser',site)
            before=digest(site)
            check(site,now=datetime(2026,12,15,2,tzinfo=timezone.utc))
            with self.assertRaisesRegex(ValueError,'Expired'):
                check(site,now=datetime(2030,1,1,tzinfo=timezone.utc))
            with self.assertRaisesRegex(ValueError,'Newer dataset'):
                prior=Path(tmp)/'prior'
                shutil.copytree(site,prior)
                p=next((prior/'data/forecasts/latest').glob('*.json'))
                info=json.loads(p.read_bytes())
                info['current_run']='20991231T1200Z'
                p.write_text(json.dumps(info))
                check(site,prior,datetime(2026,12,15,2,tzinfo=timezone.utc))
            self.assertEqual(before,digest(site))
            next((site/'data/forecasts/runs').rglob('manifest.json')).write_text('{}')
            with self.assertRaises(ValueError):
                check(site)
