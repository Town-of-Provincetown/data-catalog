from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from forecast.history_backfill import ROOT, REGION_ORDER, inventory_run, stage
from forecast.public_monitor import Failure

RUN = '20261223T1200Z'
DATASET = 'forecast.wind.gfs'
BASE = f'runs/{DATASET}/{RUN}/'


class BackfillTest(unittest.TestCase):
    def fixture(self):
        doc = dict(dataset=DATASET, run_id=RUN, layer='wind', model_id='gfs',
                   run_time='2026-12-23T12:00:00Z', issued_at='2026-12-23T16:15:00Z',
                   expires_at='2026-12-24T01:00:00Z', units='kt', valid_times=['2026-12-23T18:00:00Z'],
                   data_kind='forecast', synthetic=False)
        subsets, files = {}, {}
        for region in REGION_ORDER:
            part = dict(doc, region=region, coverage={'status': 'full'})
            data = json.dumps(part).encode()
            path = f'wind/{region}.json'
            files[ROOT + BASE + path] = data
            subsets[region] = dict(bytes=len(data), path=path, status='full', sha256=sha256(data).hexdigest())
        files[ROOT + BASE + 'manifest.json'] = json.dumps(dict(
            doc, subsets=subsets, completeness={'complete': True, 'mixed_runs': False})).encode()
        return files

    def test_all_five_regions_must_match(self):
        files = self.fixture()
        def inventory():
            return inventory_run(files.__getitem__, DATASET, RUN, BASE + 'manifest.json')
        self.assertEqual(set(inventory()['subsets']), set(REGION_ORDER))
        files[ROOT + BASE + 'wind/harbor.json'] += b' '
        with self.assertRaises(Failure):
            inventory()

    def test_no_arbitrary_manifest_paths(self):
        with self.assertRaises(Failure):
            inventory_run(None, DATASET, RUN, 'https://example.invalid/run.json')

    def test_identical_data_is_idempotent_and_corruption_is_not_replaced(self):
        with TemporaryDirectory() as temp:
            path = stage(Path(temp), {'quality': 'P'})
            self.assertEqual(path, stage(Path(temp), {'quality': 'P'}))
            path.write_bytes(b'bad')
            with self.assertRaises(Failure):
                stage(Path(temp), {'quality': 'P'})
            self.assertEqual(path.read_bytes(), b'bad')
