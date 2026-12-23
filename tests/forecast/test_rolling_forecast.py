"""Model-only publication boundary. No network or credentials required."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from deploy.railway.catalog.worker import MONITOR, SNAPSHOT, pack
from forecast.monitor import summarize_feeds
from forecast.snapshot import read
from forecast.timegrid import parse_utc
from scripts.rolling_forecast import prepare, validate

ROOT = Path(__file__).resolve().parents[2]
NOW = parse_utc('2026-12-15T01:45:00Z')


class Store:
    def __init__(self, archive, report):
        self.etags = {SNAPSHOT: 'snapshot'}
        self.objects = {SNAPSHOT: archive, MONITOR: json.dumps(report).encode()}

    def read(self, key):
        return self.objects[key]


class RollingForecastTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.prior = self.root / 'prior'
        self.candidate = self.root / 'candidate'
        self.source = ROOT / 'browser/data'
        self.report = read(self.source / MONITOR)
        shutil.copytree(self.source / 'forecasts', self.prior / 'data/forecasts')
        (self.prior / 'index.html').write_text('currently approved site')
        (self.prior / 'data' / MONITOR).write_text(json.dumps(
            dict(self.report, generated_at='2026-12-15T01:00:00Z')))

    def test_only_reachable_model_files_and_public_health_advance(self):
        self.report['feeds']['water.observed']['failure_reason'] = 'internal error detail'
        archive = pack(self.source / 'forecasts')
        # Simulate a prior pointer behind the verified producer.
        pointer = self.prior / 'data/forecasts/latest/forecast.waves.gfswave.json'
        pointer.write_text(json.dumps(dict(read(pointer), current_run='20261214T1200Z')))
        index = self.prior / 'data/forecasts/index.json'
        old = read(index)
        old['datasets']['forecast.waves.gfswave']['current_run'] = '20261214T1200Z'
        index.write_text(json.dumps(old))
        changed = prepare(Store(archive, self.report), self.prior, self.candidate, NOW)
        self.assertEqual(changed, ['forecast.waves.gfswave'])
        self.assertEqual((self.candidate / 'index.html').read_text(), 'currently approved site')
        health = self.candidate / 'data' / MONITOR
        self.assertEqual(read(health)['feeds']['water.observed']['status'], 'stale')
        self.assertNotIn('internal error detail', health.read_text())
        self.assertEqual(validate(self.candidate, self.candidate, NOW), [])
        self.assertEqual(read(pointer)['current_run'], '20261214T1200Z')
        with self.assertRaisesRegex(ValueError, 'Expired'):
            validate(self.candidate, self.prior, parse_utc('2026-12-15T05:00:00Z'))

    def test_reject_bad_health_even_when_archive_passes_integrity(self):
        shutil.copytree(self.prior, self.candidate)
        for mode in ('drill', 'missing', 'stale', 'mismatch', 'old', 'future', 'checksum'):
            with self.subTest(mode=mode):
                report = read(self.source / MONITOR)
                model = report['feeds']['forecast.wind.gfs']
                if mode == 'drill':
                    report['simulated_outage'] = True
                elif mode == 'missing':
                    del report['feeds']['water.observed']
                elif mode == 'stale':
                    model['status'] = 'stale'
                elif mode == 'mismatch':
                    model['run_time'] = '2026-12-14T12:00:00Z'
                elif mode == 'old':
                    report['generated_at'] = '2026-12-15T01:00:00Z'
                elif mode == 'future':
                    report['generated_at'] = '2026-12-15T02:00:00Z'
                else:
                    model['checks']['checksums_ok'] = False
                report['summary'] = summarize_feeds(report['feeds'])
                (self.candidate / 'data' / MONITOR).write_text(json.dumps(report))
                with self.assertRaises(ValueError), patch('scripts.rolling_forecast.check'):
                    validate(self.candidate, self.prior, NOW)

    def test_no_fallback_to_bundled_data_when_private_snapshot_missing(self):
        store = Store(None, self.report)
        store.etags[SNAPSHOT] = None
        with self.assertRaisesRegex(ValueError, 'Missing Railway snapshot'):
            prepare(store, self.prior, self.candidate, NOW)
        self.assertFalse(self.candidate.exists())
