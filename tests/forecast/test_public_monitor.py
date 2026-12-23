"""Offline signed-out delivery and private candidate comparisons."""

import hashlib
import json
import unittest
from datetime import datetime, timezone

from forecast.public_monitor import (DELIVERY, HOLD_REF, HOLD_URL, LAYER_CONFIG, MAPS,
                                     REGION_ORDER, ROOT, SPATIAL, run)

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
        with self.assertRaises(ValueError):
            self.probe(last_promotion='2026-12-21T14:00:00Z')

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

    def stage(self, damage=None):
        assets, files = [], {}
        for cfg in LAYER_CONFIG.values():
            url = DELIVERY + cfg['asset_id'] + '/1/' + cfg['filename']
            pack = json.loads(self.data[url])
            pack['schema_version'] = 1
            pack['units'] = {'field': 'unit'}
            for item in pack['models'].values():
                key = item['dataset']
                base = ROOT + 'runs/' + key + '/' + item['run_id'] + '/'
                index = json.loads(self.data[ROOT + 'index.json'])
                entry = index['datasets'][key]
                entry['manifest_path'] = base[len(ROOT):] + 'manifest.json'
                self.data[ROOT + 'latest/' + key + '.json'] = encode(entry)
                self.data[ROOT + 'index.json'] = encode(index)
                item.update(valid_times=[item['run_time']], conventions={})
                sources = {}
                views = {}
                for region in REGION_ORDER:
                    view = dict(region=region, grid={}, coverage={'status': 'ok'},
                                data={'field': [[1]]}, fields=['field'], stations=[])
                    views[region] = view
                    path = pack['layer'] + '/' + region + '.json'
                    payload = encode(dict(item, **view, units=pack['units']))
                    self.data[base + path] = payload
                    sources[region] = dict(path=path, sha256=digest(payload), status='ok')
                self.data[base + 'manifest.json'] = encode(dict(item, subsets=sources, units=pack['units']))
                item['views'] = views
            if damage and pack['layer'] == 'wind':
                damage(pack)
            body = encode(pack)
            files[cfg['filename']] = body
            assets.append(dict(id=cfg['asset_id'], path=cfg['filename'], sha256=digest(body)))
        index = self.data[ROOT + 'index.json']
        runs = {k: v['current_run'] for k, v in json.loads(index)['datasets'].items()}
        manifest = encode(dict(schema_version=1, index_sha256=digest(index),
                               runs=runs, assets=assets, edition='1'))
        base = SPATIAL + 'editions/' + digest(manifest) + '/'
        self.data[SPATIAL + 'latest.json'] = encode(dict(schema_version=1, sha256=digest(manifest)))
        self.data[base + 'manifest.json'] = manifest
        self.data.update({base + k: v for k, v in files.items()})
        return base

    def test_rolling_frozen_and_recovered_independently_of_tools(self):
        self.data = responses(6)
        self.stage()
        del self.data[MAPS]
        report = self.probe(rolling=True)
        self.assertIn('spatial_expired', report['datasets'][KEY]['alerts'])
        self.assertIn('spatial_behind', report['datasets'][KEY]['alerts'])
        self.data = responses(12)
        self.stage()
        del self.data[MAPS]
        report = self.probe(rolling=True)
        self.assertEqual(report['status'], 'ok')
        self.assertEqual(report['spatial_source'], 'rolling')

    def test_held_publication_delivery_failure_and_recovery(self):
        options = dict(rolling=True, check_hold=True, last_promotion='2026-12-20T14:00:00Z')
        tag = encode([{'ref': HOLD_REF, 'object': {'type': 'commit', 'sha': 'a' * 40}}])
        self.data = responses(6)
        self.stage()
        self.data[HOLD_URL] = tag
        frozen = self.probe(**options)
        self.assertEqual(frozen['status'], 'critical')
        self.assertEqual(frozen['hold_revision'], 'a' * 40)
        self.assertEqual(frozen['publication_alerts'], ['production_hold'])
        for row in frozen['datasets'].values():
            self.assertFalse(row['candidate']['expired'])
            self.assertIn('public_expired', row['alerts'])
            self.assertIn('spatial_behind', row['alerts'])

        self.data = responses(12)
        self.stage()
        self.data[HOLD_URL] = tag
        def outage(url):
            if url == SPATIAL + 'latest.json':
                raise OSError('private details')
            return self.data[url]
        failed = run(self.candidate, get=outage, now=NOW, **options)
        self.assertEqual(failed['status'], 'critical')
        self.assertIn('spatial_delivery', failed['datasets'][KEY]['alerts'])
        self.assertTrue(failed['hold'])
        self.assertNotIn('private details', json.dumps(failed))
        self.assertEqual(self.probe(**options)['status'], 'warning')
        self.data[HOLD_URL] = encode([{'ref': HOLD_REF + '-old'}])
        recovered = self.probe(**options)
        self.assertEqual(recovered['status'], 'ok')
        self.assertFalse(recovered['hold'])
        self.assertEqual(recovered['publication_alerts'], [])

    def test_unknown_or_changing_hold_never_reports_clear(self):
        for payload, code in [(encode({}), 'invalid'), (None, 'delivery'), (encode([]), 'changed')]:
            snapshots = iter([payload, encode([{'ref': HOLD_REF, 'object': {
                'type': 'commit', 'sha': 'b' * 40}}])])
            def get(url):
                if url != HOLD_URL:
                    return self.data[url]
                raw = next(snapshots)
                if raw is None:
                    raise OSError('private details')
                return raw
            report = run(self.candidate, get=get, now=NOW, check_hold=True)
            self.assertIsNone(report['hold'])
            self.assertEqual(report['status'], 'critical')
            self.assertIn('hold_' + code, report['publication_alerts'])
            self.assertNotIn('private details', json.dumps(report))
        self.data[HOLD_URL] = encode([])
        self.assertEqual(self.probe(check_hold=True)['publication_alerts'], ['promotion_unknown'])
        self.assertTrue(self.probe(check_hold=True, hold=True)['hold'])

    def test_rolling_checks_index_manifest_and_asset_bytes(self):
        base = self.stage()
        for url, reason in [(ROOT + 'index.json', 'spatial_index_mismatch'),
                            (base + 'manifest.json', 'spatial_checksum'),
                            (base + LAYER_CONFIG['wind']['filename'], 'spatial_checksum')]:
            raw = self.data[url]
            self.data[url] += b' '
            report = self.probe(rolling=True)
            self.assertEqual(report['status'], 'critical')
            self.assertEqual(report['datasets'][KEY]['alerts'], [reason])
            self.data[url] = raw

    def test_rehashed_wrong_run_or_incomplete_extent_rejected(self):
        for damage in (lambda pack: pack['models']['gfs'].update(run_id='20261220T0900Z'),
                       lambda pack: pack['models']['gfs']['views'].pop('harbor')):
            self.stage(damage)
            result = self.probe(rolling=True)
            self.assertEqual(result['datasets'][KEY]['alerts'], ['spatial_invalid'])
            self.assertEqual(result['datasets']['forecast.pressure.gfs']['status'], 'ok')

    def test_untrusted_pointer_cannot_redirect_requests_or_use_fixed_fallback(self):
        self.data[SPATIAL + 'latest.json'] = encode(dict(schema_version=1, sha256='../private-secret'))
        report = self.probe(rolling=True)
        self.assertEqual(report['datasets'][KEY]['alerts'], ['spatial_invalid'])
        self.assertNotIn('private-secret', json.dumps(report))

    def test_rolling_pointer_changes_mid_probe(self):
        self.stage()
        reads = 0

        def switch(url):
            nonlocal reads
            if url == SPATIAL + 'latest.json':
                reads += 1
                if reads == 2:
                    return encode(dict(schema_version=1, sha256='0' * 64))
            return self.data[url]

        report = run(self.candidate, get=switch, rolling=True, now=NOW)
        self.assertEqual(report['status'], 'critical')
        self.assertTrue(all('spatial_pointer_changed' in r['alerts'] for r in report['datasets'].values()))

    def test_grid_values_must_match_all_verified_source_views(self):
        self.stage(lambda pack: pack['models']['gfs']['views']['north-atlantic']['data'].update(field=[[9]]))
        result = self.probe(rolling=True)
        self.assertEqual(result['status'], 'critical')
        self.assertEqual(result['datasets'][KEY]['alerts'], ['public_spatial_mismatch'])
        self.assertEqual(result['datasets']['forecast.pressure.gfs']['public']['verified_views'], 5)

    def test_reject_stale_latest_and_unchecked_regional_bytes(self):
        self.stage()
        self.data[ROOT + 'latest/' + KEY + '.json'] = encode(dict(dataset=KEY, current_run='old'))
        url = ROOT + 'runs/forecast.pressure.gfs/20261220T1200Z/pressure/northeast.json'
        self.data[url] += b' '
        result = self.probe(rolling=True)
        self.assertEqual(result['datasets'][KEY]['alerts'], ['public_invalid'])
        self.assertEqual(result['datasets']['forecast.pressure.gfs']['alerts'], ['public_checksum'])

    def test_index_changes_during_probe(self):
        self.stage()
        reads = 0

        def switch(url):
            nonlocal reads
            if url == ROOT + 'index.json':
                reads += 1
                if reads == 2:
                    return self.data[url] + b' '
            return self.data[url]

        result = run(self.candidate, get=switch, rolling=True, now=NOW)
        self.assertEqual(result['status'], 'critical')
        self.assertTrue(all('public_index_changed' in r['alerts'] for r in result['datasets'].values()))
