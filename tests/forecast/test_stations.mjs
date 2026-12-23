import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fetchStations, stationReadings, stationUrls } from '../../browser/forecast/stations.mjs';
import { formatEasternTime } from '../../browser/forecast/forecast-client.mjs';

const timestamp = '2026-11-01T05:30:00Z';
const now = Date.parse(timestamp);
const at = minutes => new Date(now + minutes * 60000).toISOString();
const read = (raw, minutes = 0) => stationReadings(raw, now, now + minutes * 60000);
const stage = (primary, validTime = timestamp) => ({
  primaryName: 'Tide Height', primaryUnits: 'ft', data: [{ validTime, primary, secondary: -999 }],
});
const usgs = (changes = {}) => ({ features: [{ properties: {
  monitoring_location_id: 'USGS-420259070105600', time_series_id: '5a8911f1ef0b473dbbb3e5f0ea5618b5',
  parameter_code: '00065', statistic_id: '00011', time: timestamp, unit_of_measure: 'ft',
  approval_status: 'Provisional', qualifier: 'e', value: '-2.11', ...changes,
} }] });
const kpvc = { properties: {
  station: 'https://api.weather.gov/stations/KPVC', timestamp,
  windSpeed: { unitCode: 'wmoUnit:km_h-1', qualityControl: 'V', value: 0 },
  windDirection: { unitCode: 'wmoUnit:degree_(angle)', qualityControl: 'V', value: 360 },
  windGust: { unitCode: 'wmoUnit:km_h-1', qualityControl: 'Z', value: 18 },
} };
const coops = { predictions: [{ t: '2026-11-01 05:30', v: '0' }, { t: '2026-11-01 06:30', v: '1' }] };

test('station clocks match both catalog policies, independent of forecast horizon', () => {
  const raw = { pvhm3: { observed: stage(0), forecast: { ...stage(3, at(420)), issuedTime: timestamp } },
    kpvc, coops, usgs: usgs() };
  const readings = read(raw);
  for (const path of ['forecast', 'observations']) {
    const { feeds } = JSON.parse(readFileSync(new URL('../../' + path + '/monitoring_policy.json', import.meta.url)));
    for (const { feed_id: id, max_age_seconds: age } of feeds) {
      if (!(id in readings)) continue;
      assert.equal(readings[id].status, 'fresh');
      assert.equal(readings[id].expires_at, at(age / 60));
      assert.equal(read(raw, age / 60)[id].status, 'stale');
      assert.deepEqual(read(raw, age / 60)[id].points, []);
    }
  }
  assert.equal(read(raw, 21)['water.forecast'].status, 'fresh');
  assert.equal(readings['water.observed'].points[0].value, 0);
  assert.equal(readings['water.observed'].datum, 'MLLW');
});

test('mask missing, sentinel, synthetic, wrong unit and future observations', () => {
  for (const value of [null, '', ' ', -999, '-9999', Infinity, false]) {
    assert.equal(read({ pvhm3: { observed: stage(value) } })['water.observed'].status, 'missing');
  }
  assert.equal(read({ pvhm3: { observed: stage(1, at(6)) } })['water.observed'].status, 'clock_skew');
  assert.equal(read({ pvhm3: { forecast: stage(1) } })['water.forecast'].status, 'missing');
  assert.equal(read({ pvhm3: { observed: { ...stage(1), primaryUnits: 'm' } } })['water.observed'].status, 'missing');
  assert.equal(read({ kpvc: { ...kpvc, synthetic: true } })['wind.observed'].status, 'missing');
});

test('USGS verifies identity and preserves negative NAVD88 readings and flags', () => {
  const result = changes => read({ usgs: usgs(changes) })['water.observed-usgs-macmillan'];
  assert.equal(result().datum, 'NAVD88');
  assert.equal(result().points[0].value, -2.11);
  assert.deepEqual(result().points[0].quality, { approval: 'Provisional', qualifier: 'e' });
  for (const changes of [{ time_series_id: 'other' }, { monitoring_location_id: 'other' },
    { parameter_code: 'other' }, { approval_status: 'Withdrawn' }, { value: null }, { time: '2026-11-01T05:30' }]) {
    assert.equal(result(changes).status, 'missing');
  }
});

test('KPVC preserves calm speed and masks unverified gusts', () => {
  const wind = read({ kpvc })['wind.observed'];
  assert.equal(wind.points[0].value, 0);
  assert.equal(wind.points[0].gust, null);
  assert.equal(wind.points[0].direction, 360);
  assert.equal(wind.points[0].quality.gust, 'Z');
});

test('CO-OPS uses GMT and preserves both 01:30 Eastern times across fall-back', () => {
  const query = new URL(stationUrls(now).coops).searchParams;
  assert.equal(query.get('station'), '8446121');
  assert.equal(query.get('time_zone'), 'gmt');
  assert.equal(query.get('datum'), 'MLLW');
  const points = read({ coops })['water.astronomical'].points;
  assert.deepEqual(points.map(p => formatEasternTime(p.valid_at).tz_abbr), ['EDT', 'EST']);
  assert.deepEqual(points.map(p => p.value), [0, 1]);
  assert.equal(read({ coops }, 61)['water.astronomical'].status, 'stale');
});

test('signed-out CORS denial and HTTP errors leave independent stations available', async () => {
  const calls = [];
  const states = await fetchStations(async (url, options) => {
    calls.push(options);
    if (url.includes('water.noaa.gov')) throw new TypeError('Failed to fetch');
    if (url.includes('api.weather.gov')) return { ok: true, json: async () => ({
      properties: { ...kpvc.properties, timestamp: new Date().toISOString() },
    }) };
    return { ok: false };
  });
  assert.equal(calls.length, 4);
  assert.ok(calls.every(o => o.mode === 'cors' && o.credentials === 'omit'));
  assert.equal(states['wind.observed'].status, 'fresh');
  assert.equal(states['water.observed'].status, 'missing');
  assert.equal(states['water.astronomical'].status, 'missing');
});

test('unusable latest reports never resurrect earlier samples', () => {
  const observed = stage(2);
  observed.data.push({ validTime: at(1), primary: -999 });
  assert.equal(read({ pvhm3: { observed } })['water.observed'].status, 'missing');
  observed.data[1] = { validTime: 'invalid', primary: 1 };
  assert.equal(read({ pvhm3: { observed } })['water.observed'].status, 'missing');
  const forecast = { ...stage(2, at(-1)), issuedTime: timestamp };
  forecast.data.push({ validTime: at(30), primary: null });
  assert.equal(read({ pvhm3: { forecast } })['water.forecast'].status, 'missing');
});

test('calendar overflow cannot produce a fresh reading and explicit offsets survive spring DST', () => {
  const time = Date.parse('2026-03-01T00:00:00Z');
  const result = stationReadings({ pvhm3: { observed: stage(1, '2026-02-29T00:00:00Z') } }, time, time);
  assert.equal(result['water.observed'].status, 'missing');
  const observed = stage(1, '2026-03-08T01:54:00-05:00');
  observed.data.push({ validTime: '2026-03-08T03:00:00-04:00', primary: 2 });
  const start = Date.parse('2026-03-08T07:00:00Z');
  const points = stationReadings({ pvhm3: { observed } }, start, start)['water.observed'].points;
  assert.deepEqual(points.map(p => p.valid_at), ['2026-03-08T06:54:00.000Z', '2026-03-08T07:00:00.000Z']);
});

test('a rejected latest pier report cannot expose a previous reading as current', () => {
  for (const mismatch of [{ unit_of_measure: 'm' }, { synthetic: true }, { time_series_id: 'other' }]) {
    const reports = usgs();
    reports.features.push(...usgs({ time: at(1), ...mismatch }).features);
    assert.equal(read({ usgs: reports }, 1)['water.observed-usgs-macmillan'].status, 'missing');
  }
});

test('synthetic samples and missing KPVC speed stay unavailable even in a real response', () => {
  const observed = stage(2);
  observed.data[0].synthetic = true;
  const predictions = coops.predictions.map(p => ({ ...p, synthetic: true }));
  const states = read({ pvhm3: { observed }, coops: { predictions },
    kpvc: { properties: { ...kpvc.properties, synthetic: true } } });
  for (const key of ['water.observed', 'water.astronomical', 'wind.observed']) {
    assert.equal(states[key].status, 'missing');
  }
  const windSpeed = { unitCode: 'wmoUnit:km_h-1', value: null, qualityControl: 'Z' };
  assert.equal(read({ kpvc: { properties: { ...kpvc.properties, windSpeed } } })['wind.observed'].status, 'missing');
});

test('conflicting reports at the same UTC instant cannot win by response order', () => {
  const observed = stage(1);
  observed.data.push({ validTime: '2026-11-01T01:30:00-04:00', primary: 2 });
  for (const data of [observed.data, [...observed.data].reverse()]) {
    const result = read({ pvhm3: { observed: { ...observed, data } } });
    assert.equal(result['water.observed'].status, 'missing');
    assert.deepEqual(result['water.observed'].points, []);
  }
  observed.data.push({ validTime: at(6), primary: 3 });
  const result = read({ pvhm3: { observed } }, 6)['water.observed'];
  assert.deepEqual(result.points.map(p => p.value), [null, 3]);
});

test('duplicate observations preserve quality and refuse incomplete USGS pages', () => {
  const reports = usgs();
  reports.features.push(...usgs().features);
  const station = () => read({ usgs: reports })['water.observed-usgs-macmillan'];
  assert.equal(station().points.length, 1);
  reports.links = [{ rel: 'next', href: 'https://example.test/?offset=500' }];
  assert.equal(station().status, 'missing');
  reports.links = [];
  reports.features[1].properties.approval_status = 'Approved';
  assert.equal(station().status, 'missing');
});
