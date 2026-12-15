import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';

import {
  MemoryObservationStore,
  checkFreshness,
  davisEpochToUtc,
  davisIntervalToWindow,
  decodeCursor,
  encodeCursor,
  filterPermittedFields,
  halfOpenToUsgsInclusive,
  usgsInclusiveToHalfOpen,
  utcToDavisEpoch,
  validateObservation,
} from '../../../observations/contract.mjs';

const FIXTURES = path.resolve('observations/fixtures');
const loadJson = name => JSON.parse(fs.readFileSync(path.join(FIXTURES, name), 'utf8'));

test('ES module validates the exact shared USGS and WeatherLink fixtures and store contract', () => {
  const usgs = loadJson('usgs_samples.json').records;
  const wl = loadJson('weatherlink_samples.json').records;
  const invalid = loadJson('invalid_samples.json');

  for (const row of [...usgs, ...wl]) {
    validateObservation(row, { allowSynthetic: true });
  }

  const store = new MemoryObservationStore({ mode: 'test' });
  const r1 = store.putBatch(usgs.slice(0, 2), { expectedUnits: { gage_height_ft_navd88: 'ft' } });
  assert.equal(r1.inserted, 2);

  // Retry with different retrieved_at is unchanged
  const rRetry = store.putBatch([{ ...usgs[0], retrieved_at: '2026-11-01T05:10:00Z' }]);
  assert.equal(rRetry.unchanged, 1);

  // Revision updates accepted reading and emits affected range
  const rRev = store.putBatch([usgs[2]]);
  assert.equal(rRev.revised, 1);
  assert.equal(rRev.affected_ranges[0].min_observed_at, '2026-11-01T06:00:00Z');

  // Simultaneous current and archive at identical observed_at survive
  const rWl = store.putBatch(wl);
  assert.equal(rWl.inserted, 3);
  const both = store.range({
    station: 'example',
    start: '2025-12-31T23:59:59Z',
    end: '2026-01-01T00:00:00Z',
  });
  assert.equal(both.rows.length, 2);
  assert.deepEqual(new Set(both.rows.map(r => r.kind)), new Set(['current', 'archive']));

  // (start, end] pagination
  const p1 = store.range({
    station: 'usgs-macmillan',
    start: '2026-11-01T04:59:59Z',
    end: '2026-11-01T06:00:00Z',
    limit: 1,
    expectedStepSeconds: 360,
  });
  assert.equal(p1.rows.length, 1);
  assert.equal(p1.rows[0].values.gage_height_ft_navd88, 0.0);
  assert.ok(p1.next_cursor);

  const p2 = store.range({
    station: 'usgs-macmillan',
    start: '2026-11-01T04:59:59Z',
    end: '2026-11-01T06:00:00Z',
    cursor: p1.next_cursor,
    limit: 1,
    expectedStepSeconds: 360,
  });
  assert.equal(p2.rows.length, 1);
  assert.equal(p2.rows[0].values.gage_height_ft_navd88, -0.39);
  assert.equal(p2.next_cursor, null);
  assert.equal(p2.coverage.gaps.length, 1);

  // Negative cases match Python contract
  assert.throws(
    () =>
      validateObservation(invalid.mismatched_unit, {
        allowSynthetic: true,
        expectedUnits: { gage_height_ft_navd88: 'ft' },
      }),
    /Unit mismatch/
  );
  const liveStore = new MemoryObservationStore({ mode: 'live' });
  assert.throws(() => liveStore.putBatch([invalid.simulation_as_live]), /Synthetic/);
  assert.throws(() => validateObservation(invalid.non_utc_timestamp), /UTC timestamp/);

  const stale = checkFreshness(invalid.stale_observation.observed_at, {
    now: new Date('2026-12-15T04:30:00Z'),
    expiresAt: invalid.stale_observation.expires_at,
    maxAgeSeconds: 1200,
  });
  assert.equal(stale.stale, true);
  assert.equal(stale.age_seconds, 1800);

  // Window and cursor round trips
  const [sExcl, eIncl] = usgsInclusiveToHalfOpen('2018-01-04T15:00:00Z', '2018-01-04T18:00:00Z');
  assert.equal(sExcl, '2018-01-04T14:59:59.999Z');
  assert.deepEqual(halfOpenToUsgsInclusive(sExcl, eIncl), [
    '2018-01-04T15:00:00Z',
    '2018-01-04T18:00:00Z',
  ]);
  assert.deepEqual(davisIntervalToWindow('2026-01-01T00:05:00Z', 300), [
    '2026-01-01T00:00:00Z',
    '2026-01-01T00:05:00Z',
  ]);
  assert.equal(davisEpochToUtc(utcToDavisEpoch('2026-01-01T00:05:00Z')), '2026-01-01T00:05:00Z');
  const cur = encodeCursor('2026-11-01T05:00:00Z', 'gage_height', 'current', 0);
  assert.deepEqual(decodeCursor(cur), ['2026-11-01T05:00:00Z', 'gage_height', 'current', 0]);

  const filtered = filterPermittedFields(
    {
      version: 1,
      station: 'harbor-weather',
      sensor: 'outdoor',
      source: 'weatherlink',
      kind: 'current',
      observed_at: '2026-01-01T00:00:00Z',
      retrieved_at: '2026-01-01T00:01:00Z',
      interval_s: 0,
      values: { wind_speed_kt: 10, rx_state: 0 },
      units: { wind_speed_kt: 'kn', rx_state: 'code' },
      quality: 'ok',
      synthetic: true,
    },
    ['wind_speed_kt']
  );
  assert.deepEqual(filtered.values, { wind_speed_kt: 10 });
});
