"""Offline signed-out delivery and private candidate comparisons."""

import hashlib
import json
import unittest
from datetime import datetime, timezone

from forecast.public_monitor import DELIVERY, LAYER_CONFIG, MAPS, ROOT, run

NOW = datetime(2026, 12, 20, 15, tzinfo=timezone.utc)
KEY = 'forecast.wind.gfs'


def encode(value):
    return json.dumps(value).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def responses(hour):
    """Create tiny fake HTTP fixtures for all 11 expected model datasets."""
    responses = {}
    assets = []
    datasets = {}
    for layer, cfg in LAYER_CONFIG.items():
        common = dict(synthetic=False, data_kind='forecast', layer=layer)
        models = {}
        for model in cfg['models']:
            key = cfg['dataset_prefix'] + '.' + model
            rid = f'20261220T{hour:02}00Z'
            stamp = f'2026-12-20T{hour:02}:00:00Z'
            meta = dict(common, dataset=key, model_id=model, issued_at=stamp, run_time=stamp,
                        expires_at=f'2026-12-20T{hour + 9:02}:00:00Z')
            datasets[key] = dict(meta, current_run=rid)
            models[model] = doc = dict(meta, run_id=rid)
            base = ROOT + f'runs/{key}/{rid}/'
            path = layer + '/harbor.json'
            responses[base + path] = payload = encode(dict(doc, region='harbor'))
            subset = dict(path=path, sha256=digest(payload))
            responses[base + 'manifest.json'] = encode(dict(doc, subsets={'harbor': subset}))
        asset = cfg['asset_id']
        url = DELIVERY + asset + '/1/' + cfg['filename']
        responses[url] = raw = encode(dict(common, asset_id=asset, edition='1', models=models))
        assets.append(dict(id=asset, edition='1', url=url, sha256=digest(raw)))
    responses[ROOT + 'index.json'] = encode(dict(datasets=datasets))
    responses[MAPS] = encode(dict(assets=assets))
    return responses


class PublicMonitorTests(unittest.TestCase):
    def setUp(self):
        self.data = responses(12)
        self.candidate = json.loads(self.data[ROOT + 'index.json'])

    def probe(self, **kwargs):
        return run(self.candidate, get=self.data.__getitem__, now=NOW, **kwargs)

    def test_frozen_pointers_and_recovery(self):
        self.data = responses(6)
        report = self.probe()
        self.assertEqual(report['status'], 'critical')
        self.assertEqual(len(report['datasets']), 11)
        for row in report['datasets'].values():
            self.assertCountEqual(row['alerts'], ['public_expired', 'spatial_expired',
                                                  'public_behind', 'spatial_behind'])
            self.assertEqual(row['candidate']['age_seconds'], 10800)
        self.data = responses(12)
        self.assertEqual(self.probe()['status'], 'ok')

    def test_unexpired_divergence(self):
        self.data.update({k: v for k, v in responses(9).items() if not k.startswith(ROOT)})
        report = self.probe()
        self.assertEqual(report['status'], 'warning')
        self.assertEqual(report['datasets'][KEY]['alerts'],
                         ['spatial_behind', 'public_spatial_mismatch'])

    def test_hold_and_promotion(self):
        stamp = '2026-12-20T14:00:00Z'
        result = self.probe(hold=True, last_promotion=stamp)
        self.assertEqual(result['status'], 'warning')
        self.assertTrue(result['hold'])
        self.assertEqual(result['last_promotion'], stamp)
        self.assertIsNone(self.probe()['last_promotion'])

    def test_checksum_errors(self):
        for url in self.data:
            if url.endswith('/wind/harbor.json') or url.startswith(DELIVERY):
                self.data[url] += b' '
        row = self.probe()['datasets'][KEY]
        self.assertCountEqual(row['alerts'], ['public_checksum', 'spatial_checksum'])

    def test_delivery_failure_and_untrusted_metadata_are_redacted(self):
        def outage(url):
            raise OSError('private-secret')

        report = run(self.candidate, now=NOW, get=outage)
        self.assertEqual(report['status'], 'critical')
        self.assertCountEqual(report['datasets'][KEY]['alerts'], ['public_delivery', 'spatial_delivery'])
        self.assertNotIn('private-secret', json.dumps(report))
        self.candidate['datasets'][KEY]['current_run'] = 'private-secret'
        self.data[MAPS] = self.data[MAPS].replace(DELIVERY.encode(), b'http://private-secret/')
        report = self.probe()
        self.assertCountEqual(report['datasets'][KEY]['alerts'], ['candidate_invalid', 'spatial_invalid'])
        self.assertNotIn('private-secret', json.dumps(report))

    def test_missing_model_and_invalid_json_are_critical(self):
        del self.candidate['datasets'][KEY]
        self.data[ROOT + 'index.json'] = b'<html>'
        report = self.probe()
        self.assertEqual(report['status'], 'critical')
        self.assertCountEqual(report['datasets'][KEY]['alerts'], ['candidate_invalid', 'public_invalid'])
