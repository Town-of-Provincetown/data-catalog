from datetime import date
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from forecast.history_backfill import ROOT, REGION_ORDER, inventory_run, stage, station_report
from forecast.history_stations import capture, parse_iso_utc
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


    def test_two_day_report_preserves_missing_and_rejected_samples(self):
        first = date(2026, 12, 21)
        now = parse_iso_utc('2026-12-23T00:00:00Z')
        requests = []

        def source(url):
            requests.append(url)
            if 'tidesandcurrents' in url:
                return json.dumps(dict(predictions=[
                    dict(t='2026-12-21 23:54', v='0'),
                    dict(t='2026-12-22 00:00', v='1'),
                    dict(t='2026-12-22 00:06', v='-999'),
                    dict(t='2026-12-22 00:12', v='3'),
                    dict(t='2026-12-23 00:00', v='4'),
                ])).encode()
            raise OSError

        data = capture(day=first, days=2, now=now, get=source)
        self.assertEqual(len(set(requests)), 4)
        self.assertEqual(len(requests), 4)
        with TemporaryDirectory() as temp:
            samples, report, counts = station_report(Path(temp), first, 2, data)
            doc = json.loads(report.read_bytes())
            payload = json.loads(samples.read_bytes())
            self.assertEqual(payload['series'], data)
            self.assertFalse(payload['publication_verified'])
            self.assertEqual(payload['source'], 'agency-backfill')
            self.assertFalse(doc['publication_verified'])
            self.assertEqual(doc['source'], 'agency-backfill')
            self.assertEqual(doc['stations_sha256'], sha256(samples.read_bytes()).hexdigest())
            self.assertEqual(sha256(report.read_bytes()).hexdigest(), report.stem)
            key = 'water.astronomical'
            self.assertEqual(counts[key], 3)
            self.assertEqual(doc['coverage']['2026-12-21'][key]['count'], 1)
            second = doc['coverage']['2026-12-22']
            self.assertEqual(second[key]['longest_spacing_seconds'], 720)
            self.assertEqual(second[key]['rejected'], 1)
            self.assertIsNone(second['water.forecast']['first'])

    def test_empty_day_writes_no_evidence(self):
        with TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                station_report(Path(temp), date(2026, 12, 21), 1,
                               {'wind.observed': {'points': []}})
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_window_rejected_before_network(self):
        calls = []
        now = parse_iso_utc('2026-12-23T00:00:00Z')
        for day, days in ((None, 2), (date(2026, 12, 22), 2),
                          (date(2026, 12, 20), 3), (date(2026, 12, 21), 0)):
            with self.assertRaises(ValueError):
                capture(now=now, get=calls.append, day=day, days=days)
        self.assertFalse(calls)
