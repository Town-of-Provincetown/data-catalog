from pathlib import Path
import unittest

from forecast.monitor import summarize_feeds
from forecast.snapshot import read
from forecast.timegrid import parse_utc
from scripts.forecast_due import advances


class ForecastDueTests(unittest.TestCase):
    def setUp(self):
        data = Path(__file__).resolve().parents[2] / 'browser/data'
        self.report = read(data / 'operational-health.json')
        self.index = read(data / 'forecasts/index.json')
        self.now = parse_utc('2026-12-15T01:45:00Z')

    def check(self):
        return advances(self.report, self.index, self.now)

    def test_skip_unchanged_and_publish_new_cycles_despite_stale_gauge(self):
        self.assertEqual(self.check(), [])
        pair = ['forecast.pressure.gfs', 'forecast.wind.gfs']
        for name in pair:
            self.index['datasets'][name]['run_time'] = '2026-12-14T12:00:00Z'
        self.assertEqual(self.check(), pair)

    def test_reject_regression(self):
        self.index['datasets']['forecast.wind.gfs']['run_time'] = '2026-12-15T00:00:00Z'
        with self.assertRaisesRegex(ValueError, 'ordering'):
            self.check()

    def test_reject_mixed_monitor(self):
        self.report['feeds']['forecast.wind.gfs']['run_time'] = '2026-12-15T00:00:00Z'
        with self.assertRaisesRegex(ValueError, 'Unpaired'):
            self.check()

    def test_no_unhealthy_model(self):
        self.report['feeds']['forecast.wind.gfs']['status'] = 'stale'
        self.report['summary'] = summarize_feeds(self.report['feeds'])
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            self.check()

    def test_overdue_monitor(self):
        self.now = parse_utc('2026-12-15T02:15:00Z')
        with self.assertRaisesRegex(ValueError, 'overdue'):
            self.check()

    def test_no_drill(self):
        self.report['simulated_outage'] = True
        with self.assertRaisesRegex(ValueError, 'simulated'):
            self.check()
