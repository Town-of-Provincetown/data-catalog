import json
import unittest
from datetime import timedelta

from forecast.history_stations import (
    capture, parse_iso_utc, MAX_BYTES, USGS_SERIES_ID, USGS_SITE_ID, WIND,
)

NOW = parse_iso_utc('2026-12-24T01:00:00Z')
T = '2026-12-24T00:00:00Z'


def stage():
    return dict(primaryName='Tide Height', primaryUnits='ft', issuedTime=T,
                data=[dict(validTime=T, primary=0, unapproved='secret')])


def run(**providers):
    def get(url):
        for host, payload in providers.items():
            if host in url:
                return payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        raise OSError('secret')
    return capture(now=NOW, get=get)


class HistoryStations(unittest.TestCase):
    def test_forecast_issuance_and_stale_observation(self):
        forecast = stage()
        forecast['data'].append(dict(validTime='2026-12-23T23:59:00Z', primary=-1))
        result = run(nwps=dict(observed=stage(), forecast=forecast))
        self.assertNotIn('secret', json.dumps(result))
        self.assertEqual(result['water.observed']['status'], 'stale')
        self.assertEqual(result['water.observed']['points'][0]['value'], 0)
        self.assertIsNone(result['water.observed']['issued_at'])
        self.assertEqual(result['water.forecast']['issued_at'], T)
        self.assertEqual(len(result['water.forecast']['points']), 1)
        self.assertEqual(result['wind.observed']['status'], 'missing')

    def test_conflicts_and_sentinels(self):
        predictions = [{'t': '2026-12-24 00:' + t, 'v': v}
                       for t, v in [('00', '0'), ('06', '-999'), ('12', '2'), ('12', '1')]]
        data = run(tidesandcurrents=dict(predictions=predictions))['water.astronomical']
        self.assertEqual([p['value'] for p in data['points']], [0, None, None])
        self.assertEqual(data['kind'], 'astronomical')

    def test_outages_and_malformed_sections(self):
        for bad in (dict(synthetic=True, observed=stage()), b'{' * (MAX_BYTES + 1),
                    b'bad', dict(observed=None), dict(observed=dict(stage(), primaryUnits='m'))):
            self.assertEqual(run(nwps=bad)['water.observed']['points'], [])
        with self.assertRaises(ValueError):
            capture(now=NOW, day=NOW.date())

    def test_usgs_quality_and_pagination(self):
        feature = dict(type='Feature', properties=dict(
            time=T, parameter_code='00065', statistic_id='00011', unit_of_measure='ft',
            monitoring_location_id=USGS_SITE_ID, time_series_id=USGS_SERIES_ID,
            value='-0.17', approval_status='Provisional', qualifier='P'))
        doc = dict(features=[feature])
        key = 'water.observed-usgs-macmillan'
        data = run(usgs=doc)[key]
        self.assertEqual(data['datum'], 'NAVD88')
        self.assertEqual(data['points'][0]['quality']['approval'], 'Provisional')
        self.assertEqual(data['points'][0]['value'], -0.17)
        doc['links'] = [dict(rel='next', href='https://example.invalid')]
        self.assertEqual(run(usgs=doc)[key]['points'], [])

    def test_airport_verified_fields_and_cursor(self):
        p = dict(station=WIND.rsplit('/', 1)[0], timestamp=T,
                 windSpeed=dict(value=7, unitCode='wmoUnit:km_h-1', qualityControl='V'),
                 windGust=dict(value=8, unitCode='wmoUnit:km_h-1', qualityControl='Z'))
        doc = dict(features=[dict(properties=p)], pagination=dict(next='https://example.invalid'))
        point = run(KPVC=doc)['wind.observed']['points'][0]
        self.assertEqual(point['value'], 7)
        self.assertIsNone(point['gust'])
        p['station'] = 'wrong'
        self.assertEqual(run(KPVC=doc)['wind.observed']['points'], [])

    def test_backfill_cannot_reconstruct_prior_forecasts(self):
        def get(url):
            return json.dumps(dict(observed=stage(), forecast=stage())).encode()
        result = capture(now=NOW, get=get, day=NOW.date()-timedelta(days=1))
        self.assertEqual(result['water.forecast']['points'], [])
