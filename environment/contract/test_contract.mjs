import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import { MemoryObservationStore, validateObservation } from '../../observations/contract.mjs';
import {
  FIELD_DICTIONARY,
  assertNoSyntheticInLiveResponse,
  buildWeatherlinkObservation,
  inhgToHpa,
  mphToKnots,
  projectByAccessTier,
  rainClicksToInches,
  validateFieldValues,
} from './contract.mjs';

const FIXTURES = JSON.parse(
  fs.readFileSync(path.resolve('environment/contract/fixtures/weatherlink_fixtures.json'), 'utf8')
);

test('WeatherLink field dictionary, conversions, simultaneous current+archive, correction, gap, and second station', () => {
  assert.equal(FIELD_DICTIONARY.version, 1);
  assert.ok(FIELD_DICTIONARY.fields.wind_speed_kt);
  assert.ok(FIELD_DICTIONARY.fields.wind_gust_kt);
  assert.ok(FIELD_DICTIONARY.fields.rain_in);
  assert.ok(FIELD_DICTIONARY.fields.rain_day_cumulative_in);

  assert.equal(mphToKnots(10), 8.69);
  assert.equal(inhgToHpa(29.92), 1013.21);
  assert.equal(rainClicksToInches(5, 1), 0.05);

  // Validate #131 base example
  validateObservation(FIXTURES.canonical_example_from_issue_131, { allowSynthetic: true });

  // Simultaneous current and archive at identical timestamp both survive ingestion
  const store = new MemoryObservationStore({ mode: 'test' });
  const simRes = store.putBatch(FIXTURES.simultaneous_current_and_archive);
  assert.equal(simRes.inserted, 2);

  // Missing sensors, gap detection, and corrected archive revision
  const gapRes = store.putBatch(FIXTURES.missing_sensor_and_gap_sequence);
  assert.equal(gapRes.inserted, 2);
  const corrRes = store.putBatch([FIXTURES.corrected_archive_interval]);
  assert.equal(corrRes.revised, 1);

  const hist = store.range({
    station: 'harbor-weather',
    start: '2025-12-31T23:59:59Z',
    end: '2026-01-01T00:20:00Z',
    kind: 'archive',
    expectedStepSeconds: 300,
  });
  assert.equal(hist.rows.length, 3);
  assert.equal(hist.rows[1].values.wind_gust_kt, 15.1);
  assert.equal(hist.coverage.gaps.length, 1);
  assert.equal(hist.coverage.gaps[0].missing_intervals, 2);

  // Second synthetic station stays strictly isolated from harbor-weather
  store.putBatch([FIXTURES.second_synthetic_station]);
  const eastLatest = store.latest('harbor-east-synthetic', 'current', {
    now: new Date('2026-01-01T00:02:00Z'),
    maxAgeSeconds: 900,
  });
  assert.equal(eastLatest.outdoor.observation.values.wind_speed_kt, 14.0);
  const harborLatest = store.latest('harbor-weather', 'current', {
    now: new Date('2026-01-01T00:02:00Z'),
    maxAgeSeconds: 900,
  });
  assert.equal(harborLatest.outdoor.observation.values.wind_speed_kt, 10.0);
});

test('WeatherLink contract strips staff-only/restricted fields and rejects synthetic live responses', () => {
  const mixedRow = {
    version: 1,
    station: 'harbor-weather',
    sensor: 'outdoor',
    source: 'weatherlink',
    kind: 'current',
    observed_at: '2026-01-01T00:00:00Z',
    retrieved_at: '2026-01-01T00:01:00Z',
    interval_s: 0,
    values: {
      wind_speed_kt: 10.5,
      battery_status: 3.9,
      rx_state: -72,
      station_id: 'redacted-id',
    },
    units: {
      wind_speed_kt: 'kn',
      battery_status: 'V',
      rx_state: 'code',
      station_id: 'id',
    },
    quality: 'ok',
    synthetic: true,
  };

  const pub = projectByAccessTier(mixedRow, 'public');
  assert.deepEqual(pub.values, { wind_speed_kt: 10.5 });

  const staff = projectByAccessTier(mixedRow, 'staff');
  assert.equal(staff.values.battery_status, 3.9);
  assert.equal('station_id' in staff.values, false);

  const built = buildWeatherlinkObservation({
    davisTs: 1767225600,
    retrievedAt: '2026-01-01T00:01:00Z',
    kind: 'archive',
    intervalS: 300,
    values: { wind_speed_kt: 11.0, temp_f: 35.0 },
    synthetic: true,
  });
  assert.equal(built.window_start_at, '2025-12-31T23:55:00Z');
  assert.equal(built.window_end_at, '2026-01-01T00:00:00Z');

  assert.throws(() => assertNoSyntheticInLiveResponse([built]), /Synthetic/);
  assert.throws(() => validateFieldValues({ rh_pct: 120 }), /above max/);
});
