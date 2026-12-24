import unittest
from datetime import date, timedelta
from unittest.mock import patch
from forecast import agency_release as ar


class Target:
    def __init__(self, name):
        self.name = name
        self.keys = []

    def put(self, key, body):
        self.keys.append(key)


class Release(unittest.TestCase):
    def setUp(self):
        self.doc = dict(ar.ORIGIN, day='2026-12-21', days=2, series={
            k: dict(station=v[1], kind=v[2], attribution=v[3], points=[],
                    retrieved_at='2026-12-24T00:00:00Z') for k,v in ar.SERIES.items()})
        self.points = self.doc['series']['water.observed']['points']
        self.points.extend([dict(valid_at='2026-12-21T23:54:00Z', value=None),
                            dict(valid_at='2026-12-22T00:00:00Z', value=2)])

    def test_midnight_preserves_gap(self):
        first, second = ar.split(self.doc).values()
        self.assertEqual(first['water.observed']['points'], self.points[:1])
        self.assertEqual(second['water.observed']['points'], self.points[1:])

    def test_reject_duplicates_and_cross_namespace(self):
        self.points.append(self.points[-1])
        with self.assertRaises(ValueError):
            ar.split(self.doc)
        self.points.pop()
        self.doc['publication_verified'] = True
        with self.assertRaises(ValueError):
            ar.split(self.doc)

    def test_only_extend_without_changing_published_days(self):
        self.assertEqual(set(ar.PRIOR), {f'2026-12-{n:02}' for n in range(7, 24)})
        days = {(date(2025, 3, 1)+timedelta(days=n)).isoformat(): dict(sha256='0' * 64) for n in range(646)}
        days.update({day: dict(sha256=sha) for day, sha in ar.PRIOR.items()})
        ar.check_extension(days)
        with self.assertRaises(ValueError):
            ar.check_extension(dict(days, extra={}))
        with self.assertRaises(ValueError):
            ar.check_extension({key: val for key, val in days.items() if key != '2025-03-01'})
        days['2026-12-14']['sha256'] = '1' * 64
        with self.assertRaises(ValueError):
            ar.check_extension(days)

    def test_pinned_bytes_only_and_index_last(self):
        a, b = Target('recovery'), Target('primary')
        body = ar.encode(self.doc)
        h = ar.digest(body)
        index = ar.encode(dict(ar.ORIGIN, days={'2026-12-21': dict(sha256=h, bytes=len(body))}))
        with self.assertRaises(ValueError):
            ar.publish(index, {h:body}, a, b)
        with patch.object(ar, 'APPROVED', ar.digest(index)):
            with self.assertRaises(ValueError):
                ar.publish(index, {h:b'wrong'}, a, b)
            self.assertFalse(a.keys or b.keys)
            ar.publish(index, {h:body}, a, b)
            self.assertEqual(a.keys,b.keys)
            self.assertEqual(b.keys,['v1/objects/'+h, 'v1/objects/'+ar.digest(index)])

    def test_failed_recovery_copy_never_publishes_index_or_primary(self):
        recovery, primary = Target('recovery'), Target('primary')
        body = ar.encode(self.doc)
        sha = ar.digest(body)
        index = ar.encode(dict(ar.ORIGIN, days={'2026-12-21': dict(sha256=sha, bytes=len(body))}))
        with patch.object(ar, 'APPROVED', ar.digest(index)), patch.object(recovery, 'put', side_effect=OSError) as put:
            with self.assertRaises(OSError):
                ar.publish(index, {sha: body}, recovery, primary)
            put.assert_called_once_with('v1/objects/' + sha, body)
            self.assertFalse(primary.keys)
