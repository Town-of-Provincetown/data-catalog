import test from 'node:test';
import assert from 'node:assert/strict';

import {
  WATER_DATUM,
  WATER_DATUM_EPOCH,
  alignWaterAtCursor,
  buildUtcWindowTicks,
  evaluateCursorSeries,
  evaluateHealthOverdue,
  evaluateLayerAtCursor,
  fetchJsonSafe,
  formatEasternTime,
  parseCoopsPredictions,
  parsePvhm3Stageflow,
} from '../../browser/forecast/forecast-client.mjs';

test('DST transitions and 12/24/48h UTC mapping in America/New_York', () => {
  const w12 = buildUtcWindowTicks('2026-12-14T18:00:00Z', 12);
  const w24 = buildUtcWindowTicks('2026-12-14T18:00:00Z', 24);
  const w48 = buildUtcWindowTicks('2026-12-14T18:00:00Z', 48);
  assert.equal(w12.ticks.length, 49);
  assert.equal(w24.ticks.length, 97);
  assert.equal(w48.ticks.length, 193);

  const preSpring = formatEasternTime('2026-03-08T06:45:00Z');
  const postSpring = formatEasternTime('2026-03-08T07:00:00Z');
  assert.equal(preSpring.tz_abbr, 'EST');
  assert.equal(postSpring.tz_abbr, 'EDT');

  const fallEdt = formatEasternTime('2026-11-01T05:30:00Z');
  const fallEst = formatEasternTime('2026-11-01T06:30:00Z');
  assert.equal(fallEdt.tz_abbr, 'EDT');
  assert.equal(fallEst.tz_abbr, 'EST');
});

test('browser client aligns wind, waves, pressure, PVHM3, and CO-OPS at matching cursor UTC and MLLW datum', () => {
  const nowMs = Date.parse('2026-12-14T22:00:00Z');
  const pvhm3 = parsePvhm3Stageflow({
    observed: {
      data: [
        { validTime: '2026-12-14T21:54:00Z', primary: 4.5, secondary: -999 },
      ],
    },
    forecast: {
      issuedTime: '2026-12-14T20:00:00Z',
      data: [
        { validTime: '2026-12-14T21:00:00Z', primary: 4.0 },
        { validTime: '2026-12-14T22:00:00Z', primary: 6.0 },
        { validTime: '2026-12-14T23:00:00Z', primary: -999.0 },
      ],
    },
  }, nowMs);
  assert.equal(pvhm3.observed.status, 'fresh');
  assert.equal(pvhm3.forecast.status, 'fresh');
  assert.equal(pvhm3.forecast.points.length, 2);

  const coops = parseCoopsPredictions({
    predictions: [
      { t: '2026-12-14 21:00', v: '3.0' },
      { t: '2026-12-14 21:30', v: '3.5' },
      { t: '2026-12-14 22:00', v: '4.0' },
    ],
  });

  const water = alignWaterAtCursor(pvhm3, coops, '2026-12-14T21:30:00Z');
  assert.equal(water.datum, WATER_DATUM);
  assert.equal(water.datum_epoch, WATER_DATUM_EPOCH);
  assert.equal(water.forecast_stage_ft_mllw, 5.0);
  assert.equal(water.astro_tide_ft_mllw, 3.5);
  assert.equal(water.surge_ft, 1.5);
  assert.equal(water.forecast_interpolated, true);

  const windManifest = {
    dataset: 'forecast.wind.gfs',
    run_id: '20261214T1800Z',
    model: 'NOAA GFS 0.25deg',
    data_kind: 'forecast',
    synthetic: false,
  };
  const windSubset = {
    dataset: 'forecast.wind.gfs',
    run_id: '20261214T1800Z',
    layer: 'wind',
    model: 'NOAA GFS 0.25deg',
    data_kind: 'forecast',
    synthetic: false,
    run_time: '2026-12-14T18:00:00Z',
    issued_at: '2026-12-14T21:30:00Z',
    expires_at: '2026-12-15T06:00:00Z',
    native_step_seconds: 10800,
    valid_times: ['2026-12-14T21:00:00Z', '2026-12-15T00:00:00Z'],
    units: { wind_speed_kt: 'kn' },
    conventions: { direction_convention: 'meteorological_from_deg_true' },
    coverage: { status: 'full', gaps: [] },
    stations: {
      macmillan_pier: {
        in_coverage: true,
        status: 'available',
        series: [
          { u10_ms: 1.736, v10_ms: -9.848, wind_speed_kt: 19.44, wind_gust_kt: 24, wind_from_deg: 350 },
          { u10_ms: -1.736, v10_ms: -9.848, wind_speed_kt: 19.44, wind_gust_kt: 28, wind_from_deg: 10 },
        ],
      },
    },
  };

  const windEval = evaluateLayerAtCursor({
    subset: windSubset,
    manifest: windManifest,
    stationKey: 'macmillan_pier',
    cursorUtcIso: '2026-12-14T22:30:00Z',
    nowMs,
  });
  assert.equal(windEval.available, true);
  assert.equal(windEval.cursor.interpolated, true);
  assert.equal(windEval.cursor.value.wind_from_deg, 0);

  // Stale/expired rejection even between monitor runs
  const expiredEval = evaluateLayerAtCursor({
    subset: { ...windSubset, expires_at: '2026-12-14T21:59:00Z' },
    manifest: windManifest,
    stationKey: 'macmillan_pier',
    cursorUtcIso: '2026-12-14T22:30:00Z',
    nowMs,
  });
  assert.equal(expiredEval.available, false);
  assert.equal(expiredEval.status, 'expired');

  // Simulation rejected as operational
  const simRejected = evaluateLayerAtCursor({
    subset: { ...windSubset, synthetic: true, data_kind: 'simulation' },
    manifest: windManifest,
    stationKey: 'macmillan_pier',
    cursorUtcIso: '2026-12-14T21:00:00Z',
    nowMs,
  });
  assert.equal(simRejected.available, false);
  assert.equal(simRejected.status, 'rejected');

  // Missing and offline cases
  const missingEval = evaluateLayerAtCursor({
    subset: null,
    manifest: null,
    stationKey: 'macmillan_pier',
    cursorUtcIso: '2026-12-14T21:00:00Z',
    nowMs,
  });
  assert.equal(missingEval.status, 'missing');

  const outsideCursor = evaluateCursorSeries(
    ['2026-12-14T21:00:00Z', '2026-12-15T00:00:00Z'],
    [1010, null],
    '2026-12-14T22:30:00Z',
    'scalar',
    10800
  );
  assert.equal(outsideCursor.available, false);
  assert.equal(outsideCursor.reason, 'missing_bracket_value');
});

import fs from 'node:fs';
import path from 'node:path';

test('browser client interpolates wave partitions, pressure inHg changes, overdue monitor, and offline fetch', async () => {
  const waveMid = evaluateCursorSeries(
    ['2026-12-14T18:00:00Z', '2026-12-14T21:00:00Z'],
    [
      {
        wave_height_ft: 2.0,
        wave_period_s: 4.0,
        wave_from_deg: 350,
        wind_waves: { height_ft: 1.5, period_s: 3.0, from_deg: 350 },
        swell: { height_ft: 1.0, period_s: 8.0, from_deg: 100 },
      },
      {
        wave_height_ft: 4.0,
        wave_period_s: 6.0,
        wave_from_deg: 10,
        wind_waves: { height_ft: 3.5, period_s: 5.0, from_deg: 10 },
        swell: null,
      },
    ],
    '2026-12-14T19:30:00Z',
    'wave_vector',
    10800
  );
  assert.equal(waveMid.available, true);
  assert.equal(waveMid.value.wave_height_ft, 3);
  assert.equal(waveMid.value.wave_from_deg, 0);
  assert.equal(waveMid.value.wind_waves.height_ft, 2.5);
  assert.equal(waveMid.value.wind_waves.from_deg, 0);
  assert.equal(waveMid.value.swell, null);

  // Also test real published DWD GWAM harbor subset partitions + native_step_seconds
  const gwamPtr = JSON.parse(fs.readFileSync(path.resolve('browser/data/forecasts/latest/forecast.waves.dwd-gwam.json'), 'utf8'));
  const gwamMan = JSON.parse(fs.readFileSync(path.resolve('browser/data/forecasts', gwamPtr.manifest_path), 'utf8'));
  const gwamSub = JSON.parse(fs.readFileSync(path.resolve('browser/data/forecasts/runs/forecast.waves.dwd-gwam', gwamMan.run_id, gwamMan.subsets.harbor.path), 'utf8'));
  const midIso = new Date(Date.parse(gwamSub.valid_times[2]) + 45 * 60 * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const gwamEval = evaluateLayerAtCursor({
    subset: gwamSub,
    manifest: gwamMan,
    stationKey: 'macmillan_pier',
    cursorUtcIso: midIso,
    nowMs: Date.parse(gwamSub.valid_times[0]) + 3600 * 1000,
  });
  assert.equal(gwamEval.available, true);
  assert.equal(gwamEval.native_step_seconds, 10800);
  assert.equal(gwamEval.cursor.native_step_seconds, 10800);
  assert.ok(gwamEval.cursor.value.wind_waves.height_ft != null);
  assert.ok(gwamEval.cursor.value.swell.height_ft != null);

  const pressMissing = evaluateCursorSeries(
    ['2026-12-14T18:00:00Z', '2026-12-14T21:00:00Z'],
    [
      { mslp_hpa: 1020.0, mslp_inhg: 30.121, delta_3h_hpa: null, delta_3h_inhg: null, trend: 'unavailable', change_reason: 'missing_history' },
      { mslp_hpa: 1016.0, mslp_inhg: 30.002, delta_3h_hpa: -4.0, delta_3h_inhg: -0.118, trend: 'falling', change_reason: null },
    ],
    '2026-12-14T19:30:00Z',
    'pressure',
    10800
  );
  assert.equal(pressMissing.available, true);
  assert.equal(pressMissing.value.mslp_hpa, 1018);
  assert.equal(pressMissing.value.delta_3h_hpa, null);
  assert.equal(pressMissing.value.change_reason, 'missing_history');

  const pressActive = evaluateCursorSeries(
    ['2026-12-14T21:00:00Z', '2026-12-15T00:00:00Z'],
    [
      { mslp_hpa: 1016.0, delta_3h_hpa: -4.0 },
      { mslp_hpa: 1012.0, delta_3h_hpa: -4.0 },
    ],
    '2026-12-14T22:30:00Z',
    'pressure',
    10800
  );
  assert.equal(pressActive.value.delta_3h_hpa, -4);
  assert.equal(pressActive.value.delta_3h_inhg, -0.118);
  assert.equal(pressActive.value.trend, 'falling');

  const overdueYes = evaluateHealthOverdue(
    { generated_at: '2026-12-15T00:00:00Z', scheduler_interval_seconds: 900 },
    Date.parse('2026-12-15T00:35:00Z')
  );
  assert.equal(overdueYes.overdue, true);
  const overdueNo = evaluateHealthOverdue(
    { generated_at: '2026-12-15T00:00:00Z', scheduler_interval_seconds: 900 },
    Date.parse('2026-12-15T00:10:00Z')
  );
  assert.equal(overdueNo.overdue, false);

  const offlineRes = await fetchJsonSafe(async () => {
    throw new Error('ECONNREFUSED');
  }, 'https://example.invalid/catalog.json');
  assert.equal(offlineRes.ok, false);
  assert.match(offlineRes.error, /ECONNREFUSED/);
});

