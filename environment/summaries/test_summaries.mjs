import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { buildWeatherlinkObservation } from '../contract/contract.mjs';
import { ArchiveMemoryStore } from '../archive/memory_store.mjs';
import {
  buildPeriodSummary,
  circularMeanDeg,
  computeRainFromCumulativeWithResets,
  easternHoursInDay,
  recomputeAffectedPeriods,
  summarizeDayWithHours,
  summarizeMonth,
} from './aggregator.mjs';
import { getWeatherSummaries } from './handler.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SUMMARY_SCHEMA = JSON.parse(
  fs.readFileSync(
    path.join(__dirname, '..', '..', 'observations', 'schema', 'summary.schema.json'),
    'utf8'
  )
);
const CORRECTION_FIXTURE = JSON.parse(
  fs.readFileSync(
    path.join(__dirname, '..', 'archive', 'fixtures', 'correction_fixture.json'),
    'utf8'
  )
);

function assertMatchesSummarySchema(summary) {
  for (const field of SUMMARY_SCHEMA.required) {
    assert.ok(field in summary, `Missing required summary field: ${field}`);
  }
  assert.equal(summary.version, 1);
  assert.ok(['hourly', 'daily', 'monthly'].includes(summary.period_kind));
  assert.ok(summary.window_start_utc.endsWith('Z'));
  assert.ok(summary.window_end_utc.endsWith('Z'));
}

test('Hand-calculated fixture: wind across North, weighted mean speed, peak gust, rain reset, different sensor windows, and multi-page reads', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });
  const currentRow = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'current',
    observedAt: '2026-01-15T05:05:00Z',
    retrievedAt: '2026-01-15T05:06:00Z',
    intervalS: 0,
    values: { wind_speed_kt: 99.0, rain_day_cumulative_in: 5.0, temp_f: 99.0 },
    synthetic: true,
  });

  // Two 5-minute outdoor intervals straddling North (350 deg at 10 kt, 10 deg at 10 kt -> 0.0 deg mean!)
  const arch1 = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-01-15T05:05:00Z',
    retrievedAt: '2026-01-15T05:06:00Z',
    intervalS: 300,
    values: {
      wind_speed_kt: 10.0,
      wind_gust_kt: null, // missing gust should yield partial gust coverage
      wind_from_deg_true: 350.0,
      temp_f: 30.0,
      temp_lo_f: 29.5,
      temp_hi_f: 30.5,
      rain_in: 0.04,
    },
    quality: 'partial',
    synthetic: true,
  });
  const arch2 = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-01-15T05:10:00Z',
    retrievedAt: '2026-01-15T05:11:00Z',
    intervalS: 300,
    values: {
      wind_speed_kt: 20.0,
      wind_gust_kt: 28.0,
      wind_from_deg_true: 10.0,
      wind_gust_from_deg_true: 15.0,
      temp_f: 34.0,
      temp_lo_f: 33.5,
      temp_hi_f: 34.5,
      rain_in: 0.06,
    },
    synthetic: true,
  });
  // Barometer reporting on a 15-minute (900s) window (different from 300s outdoor window!)
  const bar1 = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'barometer',
    kind: 'archive',
    observedAt: '2026-01-15T05:15:00Z',
    retrievedAt: '2026-01-15T05:16:00Z',
    intervalS: 900,
    values: {
      bar_sea_level_inhg: 29.72,
      bar_sea_level_hpa: 1006.43,
    },
    synthetic: true,
  });

  store.putBatch([currentRow, arch1, arch2, bar1]);

  // Verify circular vector mean symmetric case first (equal speeds -> exact 0 deg North)
  assert.equal(
    circularMeanDeg([
      { deg: 350, weight: 10 },
      { deg: 10, weight: 10 },
    ]),
    0
  );

  // Compute hourly summary across small pageLimit=1 to verify multi-page range pagination
  const res = await buildPeriodSummary({
    store,
    station: 'harbor-weather',
    periodKind: 'hourly',
    periodLabelEastern: '2026-01-15 00:00 EST (-05:00)',
    windowStartUtc: '2026-01-15T05:00:00Z',
    windowEndUtc: '2026-01-15T06:00:00Z',
    pageLimit: 1,
  });
  assertMatchesSummarySchema(res);
  // Current snapshot (99 kt / 5.0 rain / 99F) MUST be ignored completely!
  assert.equal(res.metrics.wind_speed_mean_kt, 15.0);
  // Vector mean weighted by speed*interval: 350*10 + 10*20 leans toward ~3.4 deg true North
  assert.ok(res.metrics.wind_dir_vector_mean_deg_true >= 0 && res.metrics.wind_dir_vector_mean_deg_true <= 10);
  assert.equal(res.metrics.wind_gust_max_kt, 28.0);
  assert.equal(res.metrics.wind_gust_max_at_utc, '2026-01-15T05:10:00Z');
  assert.equal(res.metrics.wind_gust_window_start_utc, '2026-01-15T05:05:00Z');
  assert.equal(res.metrics.temp_min_f, 29.5);
  assert.equal(res.metrics.temp_max_f, 34.5);
  assert.equal(res.metrics.temp_mean_f, 32.0);
  assert.equal(res.metrics.rain_total_in, 0.1);
  assert.equal(res.metrics.bar_sea_level_min_inhg, 29.72);
  // Per-measure expected counts honor different reporting intervals (300s -> 12/hr vs 900s -> 4/hr)
  assert.equal(res.coverage.per_measure.wind_speed_kt.expected_count, 12);
  assert.equal(res.coverage.per_measure.wind_gust_kt.observed_count, 1);
  assert.equal(res.coverage.per_measure.bar_sea_level_inhg.expected_count, 4);
  assert.equal(res.metrics.measure_states.wind_gust, 'partial');

  // Counter reset helper check: 0 -> 0.15 -> 0.25 -> reset -> 0.03 == 0.28
  assert.equal(computeRainFromCumulativeWithResets([0, 0.15, 0.25, 0.03]), 0.28);
});

test('Distinguishes calm, zero, partial, and unknown; handles DST spring-forward (23h) and fall-back (25h + repeated 01:00)', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });

  // Calm wind (0 kt, dir null) + zero rain (0.0 in) on 2026-03-08 (Spring forward 23h)
  const springRow = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-03-08T10:00:00Z',
    retrievedAt: '2026-03-08T10:01:00Z',
    intervalS: 300,
    values: {
      wind_speed_kt: 0,
      wind_gust_kt: 0,
      wind_from_deg_true: null,
      temp_f: 41.0,
      rain_in: 0,
    },
    synthetic: true,
  });

  // Fall-back day 2026-11-01: samples in BOTH repeated 01:00 hours (05:05Z = 01:05 EDT, 06:05Z = 01:05 EST)
  const fallEdt = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-11-01T05:05:00Z',
    retrievedAt: '2026-11-01T05:06:00Z',
    intervalS: 300,
    values: { wind_speed_kt: 8.0, temp_f: 52.0, rain_in: 0.0 },
    synthetic: true,
  });
  const fallEst = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-11-01T06:05:00Z',
    retrievedAt: '2026-11-01T06:06:00Z',
    intervalS: 300,
    values: { wind_speed_kt: 14.0, temp_f: 48.0, rain_in: 0.12 },
    synthetic: true,
  });

  store.putBatch([springRow, fallEdt, fallEst]);

  // Empty period -> unknown & withheld
  const emptyRes = await summarizeMonth({ store, yearMonth: '2025-12' });
  assert.equal(emptyRes.quality, 'unknown');
  assert.equal(emptyRes.withheld, true);
  assert.equal(emptyRes.metrics.measure_states.wind, 'unknown');
  assert.equal(emptyRes.metrics.measure_states.rain, 'unknown');

  // Calm / zero checks on spring hour
  const springHour = await buildPeriodSummary({
    store,
    periodKind: 'hourly',
    periodLabelEastern: '2026-03-08 06:00 EDT (-04:00)',
    windowStartUtc: '2026-03-08T09:00:00Z',
    windowEndUtc: '2026-03-08T10:00:00Z',
  });
  assert.equal(springHour.metrics.measure_states.wind, 'calm');
  assert.equal(springHour.metrics.measure_states.wind_gust, 'calm');
  assert.equal(springHour.metrics.wind_dir_vector_mean_deg_true, null);

  // Spring forward 23-hour day check
  const springHours = easternHoursInDay('2026-03-08');
  assert.equal(springHours.length, 23);

  // Fall back 25-hour day check with repeated 01:00 EDT and 01:00 EST kept separate
  const fallDay = await summarizeDayWithHours({ store, dateStr: '2026-11-01' });
  assert.equal(fallDay.hourly.length, 25);
  const hEdt = fallDay.hourly.find(h => h.period_label_eastern.includes('01:00 EDT'));
  const hEst = fallDay.hourly.find(h => h.period_label_eastern.includes('01:00 EST'));
  assert.ok(hEdt && hEst);
  assert.equal(hEdt.window_start_utc, '2026-11-01T05:00:00Z');
  assert.equal(hEst.window_start_utc, '2026-11-01T06:00:00Z');
  assert.equal(hEdt.metrics.wind_speed_mean_kt, 8.0);
  assert.equal(hEdt.metrics.measure_states.rain, 'partial');
  assert.equal(hEst.metrics.wind_speed_mean_kt, 14.0);
  assert.equal(hEst.metrics.rain_total_in, 0.12);
  assert.equal(fallDay.daily.metrics.wind_speed_mean_kt, 11.0);
  assert.equal(fallDay.daily.metrics.rain_total_in, 0.12);
});

test('Correction recomputes affected day and month reproducibly with upstream disabled', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });
  store.putBatch(CORRECTION_FIXTURE.initial_rows);

  const beforeDay = await getWeatherSummaries({ store, periodKind: 'daily', period: '2026-01-15' });
  const beforeMonth = await getWeatherSummaries({ store, periodKind: 'monthly', period: '2026-01' });
  assert.equal(beforeDay.summaries[0].metrics.rain_total_in, 0.1);
  assert.equal(beforeMonth.summaries[0].metrics.rain_total_in, 0.1);
  assert.equal(beforeMonth.summaries[0].input_revisions.max_revision, 1);

  // Apply late correction from #133 fixture and rebuild affected periods
  const corrRes = store.putBatch(CORRECTION_FIXTURE.correction_rows);
  const rebuilt = await recomputeAffectedPeriods({
    store,
    station: 'harbor-weather',
    affectedRanges: corrRes.affected_ranges,
  });

  assert.equal(rebuilt.daily[0].metrics.rain_total_in, 0.18);
  assert.equal(rebuilt.daily[0].metrics.wind_gust_max_kt, 20.855);
  assert.equal(rebuilt.daily[0].input_revisions.max_revision, 2);

  // Monthly summary MUST reflect corrected day (0.04 + 0.14 = 0.18)
  assert.equal(rebuilt.monthly[0].period_label_eastern, '2026-01');
  assert.equal(rebuilt.monthly[0].metrics.rain_total_in, 0.18);
  assert.equal(rebuilt.monthly[0].input_revisions.max_revision, 2);
  assert.equal(rebuilt.monthly[0].parent_edition, 'weather.history-harbor@2026-12-15.1');

  // Reproducibility: running twice from identical inputs yields identical output
  const again = await summarizeMonth({ store, yearMonth: '2026-01' });
  assert.deepEqual(again, rebuilt.monthly[0]);
});
