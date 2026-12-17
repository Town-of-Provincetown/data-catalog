import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  HARBOR_SHELTER_DISCLAIMER,
  buildComparisonHorizon,
  circularLerpDeg,
  computeMslpTendency3h,
  evaluateWavesAtPoint,
  evaluateWeatherCursorState,
  evaluateWindAtPoint,
  extractMslpIsobars,
  formatEasternCursor,
  normalizeStationObservations,
  rotateHrrrWindLccToEarth,
  stepWindParticles,
} from '../../maps/client/weather.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');

test('browser/maps/weather.mjs is byte-identical to maps/client/weather.mjs', () => {
  const a = fs.readFileSync(path.join(REPO_ROOT, 'maps/client/weather.mjs'));
  const b = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/weather.mjs'));
  assert.equal(Buffer.compare(a, b), 0);
});

test('#207 wind vectors, wraparound, calm, missing gusts, reduced motion, and expiry', () => {
  assert.equal(circularLerpDeg(358, 2, 0.5), 0);
  const [ue, vn] = rotateHrrrWindLccToEarth(0, 10, -70.1822);
  assert.ok(Math.abs(Math.hypot(ue, vn) - 10) < 1e-6);

  const windPack = {
    synthetic: false,
    data_kind: 'forecast',
    models: {
      hrrr: {
        model: 'NOAA HRRR 3km CONUS',
        provider: 'NOAA NCEP',
        run_id: '20261214T1800Z',
        run_time: '2026-12-14T18:00:00Z',
        issued_at: '2026-12-14T20:15:00Z',
        expires_at: '2099-01-01T00:00:00Z',
        native_step_seconds: 10800,
        valid_times: ['2026-12-14T18:00:00Z', '2026-12-14T21:00:00Z'],
        conventions: { calm_threshold_ms: 0.05 },
        views: {
          harbor: {
            grid: { longitudes: [-70.2, -70.1], latitudes: [42.0, 42.1] },
            data: {
              u10_ms: [[0, 0, 0, 0], [4, 4, 4, 4]],
              v10_ms: [[0, 0, 0, 0], [3, 3, 3, 3]],
              wind_speed_kt: [[0, 0, 0, 0], [9.7, 9.7, 9.7, 9.7]],
              wind_gust_kt: [[null, null, null, null], [15.5, 15.5, 15.5, 15.5]],
              wind_from_deg: [[355, 355, 355, 355], [5, 5, 5, 5]],
            },
          },
        },
      },
    },
  };

  const calm = evaluateWindAtPoint(windPack, {
    model: 'hrrr',
    lon: -70.15,
    lat: 42.05,
    cursorUtcIso: '2026-12-14T18:00:00Z',
    nowMs: Date.parse('2026-12-15T00:00:00Z'),
  });
  assert.equal(calm.calm, true);
  assert.equal(calm.missing_gust, true);
  assert.equal(calm.wind_gust_kt, null);

  const outCov = evaluateWindAtPoint(windPack, {
    model: 'hrrr',
    lon: -55.0,
    lat: 42.05,
    cursorUtcIso: '2026-12-14T18:00:00Z',
    nowMs: Date.parse('2026-12-15T00:00:00Z'),
  });
  assert.equal(outCov.outside_coverage, true);

  const expired = evaluateWindAtPoint(windPack, {
    model: 'hrrr',
    lon: -70.15,
    lat: 42.05,
    cursorUtcIso: '2026-12-14T18:00:00Z',
    nowMs: Date.parse('2100-01-01T00:00:00Z'),
  });
  assert.equal(expired.expired, true);
  assert.equal(expired.available, false);

  const reduced = stepWindParticles([{ lon: -70.15, lat: 42.05 }], () => ({
    available: true,
    u10_ms: 4,
    v10_ms: 3,
    wind_speed_kt: 9.7,
    wind_from_deg: 233,
    wind_toward_deg: 53,
  }), { reducedMotion: true });
  assert.equal(reduced.mode, 'static_barbs');
  assert.equal(reduced.animating, false);
  assert.equal(reduced.barbs.length, 1);
});

test('#208 waves distinguish total sea vs swell, mask land, and never add Hs to water level', () => {
  const wavePack = {
    synthetic: false,
    data_kind: 'forecast',
    models: {
      'ecmwf-wam': {
        model: 'ECMWF WAM 0.25deg',
        provider: 'ECMWF',
        run_id: '20261214T1800Z',
        expires_at: '2099-01-01T00:00:00Z',
        native_step_seconds: 10800,
        valid_times: ['2026-12-14T18:00:00Z'],
        views: {
          harbor: {
            grid: { longitudes: [-70.2, -70.1], latitudes: [42.0, 42.1], resolution: '0.25 deg' },
            data: {
              wave_height_ft: [[null, 3.2, null, 3.4]],
              wave_period_s: [[null, 7.0, null, 7.2]],
              wave_from_deg: [[null, 90, null, 90]],
              swell_height_ft: [[null, 1.8, null, 1.9]],
              swell_period_s: [[null, 11.0, null, 11.0]],
              swell_from_deg: [[null, 110, null, 110]],
            },
          },
        },
      },
    },
  };
  const masked = evaluateWavesAtPoint(wavePack, {
    lon: -70.15,
    lat: 42.05,
    cursorUtcIso: '2026-12-14T18:00:00Z',
    nowMs: Date.parse('2026-12-15T00:00:00Z'),
  });
  assert.equal(masked.masked, true);
  assert.equal(masked.add_hs_to_water_level, false);
  assert.equal(masked.harbor_shelter_disclaimer, HARBOR_SHELTER_DISCLAIMER);
});

test('#209 isobars skip nulls, 3h tendency avoids -0.0, Eastern DST works, stations mask -999', () => {
  const iso = extractMslpIsobars([-70.2, -70.1], [42.0, 42.1], [1002, 1006, 1002, null], {
    intervalHpa: 4,
    minHpa: 1004,
    maxHpa: 1004,
  });
  assert.equal(iso.length, 0);

  const tend = computeMslpTendency3h([1014.0, 1014.0], ['2026-12-14T18:00:00Z', '2026-12-14T21:00:00Z'], 1, 'r1');
  assert.equal(Object.is(tend.delta_3h_hpa, -0), false);
  assert.equal(tend.delta_3h_hpa, 0);

  const est = formatEasternCursor('2026-03-08T06:00:00Z');
  const edt = formatEasternCursor('2026-03-08T08:00:00Z');
  assert.equal(est.tz_abbr, 'EST');
  assert.equal(edt.tz_abbr, 'EDT');
  assert.equal(buildComparisonHorizon('2026-12-14T18:00:00Z', 12).ticks.length, 49);

  const obs = normalizeStationObservations({
    usgs: { water_level_ft: 2.1, valid_time: '2026-12-14T18:00:00Z' },
    pvhm3: { primary: -999, validTime: '2026-12-14T18:00:00Z' },
    kpvcMetar: { wind_speed_kt: 11, wind_gust_kt: null },
  });
  assert.equal(obs.stations.usgs_macmillan.datum, 'NAVD88');
  assert.equal(obs.stations.pvhm3.value, null);
  assert.equal(obs.stations.kpvc.gust_reported, false);
  assert.equal(obs.inverse_barometer_applied, false);
  assert.equal(obs.silent_substitution, false);

  const state = evaluateWeatherCursorState({}, { cursorUtcIso: '2026-12-14T18:00:00Z' });
  assert.equal(state.silent_model_substitution, false);
  assert.equal(state.add_hs_to_water_level, false);
});
