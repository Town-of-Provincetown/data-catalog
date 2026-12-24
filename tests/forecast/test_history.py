"""Contract tests for the synthetic, offline Tools playback handoff."""
import hashlib
import json
from pathlib import Path
import unittest

from forecast.history import query, verify_index
from forecast.timegrid import parse_utc, NY_TZ

ROOT = Path(__file__).parent / 'fixtures/history/v1'
INDEX = (ROOT / 'index.json').read_bytes()
GFS = 'forecast.wind.gfs'
GAUGE = 'water.observed'


def stamp(hour):
    return f'2026-11-01T{hour:02}:00:00Z'


def read(path):
    return (ROOT / path).read_bytes()


def encode(doc):
    return json.dumps(doc).encode()


class HistoricalFixtures(unittest.TestCase):
    def test_fallback_hour_and_half_open_gaps(self):
        data = query(INDEX, read, GAUGE, stamp(4), stamp(8))
        self.assertTrue(data['synthetic'])
        self.assertEqual([g['reason'] for g in data['gaps']], ['expired', 'missing'])
        self.assertEqual([parse_utc(p['valid_at']).astimezone(NY_TZ).strftime('%H %Z')
                          for p in data['records']], ['01 EDT', '01 EST'])
        self.assertEqual(query(INDEX, read, GAUGE, stamp(4), stamp(5))['records'], [])
        self.assertEqual(query(INDEX, read, GAUGE, stamp(8), stamp(9))['gaps'], [])

    def test_forecast_version_pinned_through_rollover_and_rollback(self):
        old = json.loads(INDEX)
        old['records'] = [p for p in old['records'] if p['issued_at'] != stamp(1)]
        issued = '2026-10-31T19:00:00Z'
        for index, count in [(encode(old), 1), (INDEX, 2), (encode(old), 1)]:
            self.assertEqual(len(query(index, read, GFS, stamp(5), stamp(6))['records']), count)
            point, = query(index, read, GFS, stamp(5), stamp(6), issued_at=issued)['records']
            self.assertEqual(point['value'], 10)
            self.assertEqual(query(index, read, GFS, stamp(5), stamp(6), issued_at=stamp(3))['records'], [])

    def test_bad_index_before_reads(self):
        for change in [
            lambda d: d.update(synthetic=False),
            lambda d: d['records'][0].update(sha256='../outside'),
            lambda d: d['records'][0].update(issued_at=stamp(1)),
            lambda d: d['records'][-1].update(issued_at=stamp(7)),
            lambda d: d['records'][0].update(valid_at=stamp(4)),
            lambda d: d['records'][0].update(station='KPVC'),
            lambda d: d['records'][-1].update(extent='northeast'),
            lambda d: d['gaps'].append(d['gaps'][0]),
            lambda d: d['records'].append(d['records'][0]),
        ]:
            index = json.loads(INDEX)
            change(index)
            with self.assertRaises(ValueError):
                query(encode(index), self.fail, GAUGE, stamp(4), stamp(8))

    def test_bounds(self):
        with self.assertRaises(ValueError):
            verify_index(b' ' * 262144 + INDEX)
        for end in [stamp(5), '2026-11-02T06:00:00Z', '2026-11-01T01:00:00-05:00']:
            with self.assertRaises(ValueError):
                query(INDEX, self.fail, GAUGE, stamp(5), end)

    def test_tampering_and_rehashed_wrong_metadata(self):
        with self.assertRaises(ValueError):
            query(INDEX, lambda key: read(key) + b' ', GAUGE, stamp(5), stamp(6))
        for patch in [dict(synthetic=False), dict(datum='NAVD88'), dict(value=-999),
                      dict(value=True), dict(quality='verified'), dict(valid_at=stamp(6))]:
            doc = json.loads(INDEX)
            row = doc['records'][0]
            raw = encode(dict(json.loads(read('objects/' + row['sha256'] + '.json')), **patch))
            row['sha256'] = hashlib.sha256(raw).hexdigest()
            with self.assertRaises(ValueError):
                query(encode(doc), lambda _: raw, GAUGE, stamp(5), stamp(6))
