/**
 * Tests for #135 WeatherLink candidate release wiring, multi-station reuse, security gates, lifecycle, and storm replay.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { ArchiveMemoryStore } from '../archive/memory_store.mjs';
import { WeatherLinkServiceRouter } from './service.mjs';
import { exerciseWeatherLinkLifecycle } from './railway_wiring.mjs';
import { runWeatherLinkStormReplay } from './storm_replay.mjs';

function makeDavisCurrentPayload(tsSec) {
  return {
    sensors: [
      {
        sensor_type: 45,
        data: [
          {
            ts: tsSec,
            wind_speed_last: 14,
            wind_speed_avg_last_2_min: 13.0,
            wind_speed_avg_last_10_min: 12.0,
            wind_speed_hi_last_10_min: 18.0,
            wind_speed_hi_last_2_min: 16.0,
            wind_dir_last: 350,
            wind_dir_at_hi_speed_last_10_min: 355,
            temp: 59.0,
            hum: 78,
            dew_point: 52.1,
            rain_rate_last_in: 0.04,
            rainfall_daily_in: 0.16,
            solar_rad: 0,
            uv_index: 0,
          },
        ],
      },
      {
        sensor_type: 242,
        data: [
          {
            ts: tsSec,
            bar_sea_level: 29.88,
            bar_absolute: 29.85,
            bar_trend: -0.06,
          },
        ],
      },
    ],
  };
}

function makeDavisHistoricPayload(tsList, windAvg = 12) {
  return {
    sensors: [
      {
        sensor_type: 45,
        data: tsList.map((ts, idx) => ({
          ts,
          arch_int: 300,
          wind_speed_avg: windAvg + idx,
          wind_speed_hi: windAvg + 6 + idx,
          wind_dir_of_prevail: 350,
          temp_avg: 58.0 + idx * 0.5,
          temp_hi: 59.0 + idx * 0.5,
          temp_lo: 57.5 + idx * 0.5,
          hum_last: 78,
          dew_point_out: 51.5,
          rainfall_clicks: 2,
          rain_size: 1,
          rain_rate_hi_in: 0.24,
          solar_rad: 80,
          uv_index: 1,
        })),
      },
      {
        sensor_type: 242,
        data: tsList.map(ts => ({
          ts,
          arch_int: 300,
          bar_sea_level: 29.88,
          bar_absolute: 29.85,
        })),
      },
    ],
  };
}

test('Candidate harbor-weather blocks live routes, denies restricted fields by direct URL, and supports second synthetic station', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });
  const router = new WeatherLinkServiceRouter({ store });

  // Register real station at candidate/metadata-only per #131 pending Davis credentials
  router.registerStation({
    station: 'harbor-weather',
    title: 'Provincetown Harbor Weather Station',
    status: 'candidate',
    access: 'public',
    synthetic: false,
  });

  // Register second synthetic station using same provider without adding a second provider
  router.registerStation({
    station: 'harbor-weather-north',
    title: 'Provincetown North Breakwater Weather (Synthetic)',
    status: 'approved',
    access: 'public',
    synthetic: true,
  });

  const candDisc = await router.handle('/v1/environment/stations/harbor-weather');
  assert.equal(candDisc.status, 200);
  assert.equal(candDisc.body.links.latest, null);

  const candDirect = await router.handle('/v1/environment/stations/harbor-weather/latest');
  assert.equal(candDirect.status, 403);
  assert.equal(candDirect.body.error.code, 'candidate_metadata_only');

  // Direct URL requesting restricted device/diagnostic fields denied 403
  const restrictedDirect = await router.handle('/v1/environment/stations/harbor-weather-north/exports', {
    query: { month: '2026-12', fields: 'wind_speed_kt,did,battery_status' },
  });
  assert.equal(restrictedDirect.status, 403);
  assert.equal(restrictedDirect.body.error.code, 'access_restricted');

  // Direct URL with tier=staff_only denied 403
  const staffDirect = await router.handle('/v1/environment/stations/harbor-weather-north/latest', {
    query: { tier: 'staff_only' },
  });
  assert.equal(staffDirect.status, 403);
});

test('Full Railway lifecycle, offline archive/export reads, and catalog-discovery storm replay on synthetic station', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });
  const router = new WeatherLinkServiceRouter({ store });
  router.registerStation({
    station: 'harbor-weather-north',
    title: 'Provincetown North Breakwater Weather (Synthetic)',
    status: 'approved',
    access: 'public',
    synthetic: true,
  });

  const backfillStartIso = '2026-01-02T00:00:00Z';
  const backfillEndIso = '2026-01-04T00:00:00Z';
  const nowIso = '2026-01-04T00:01:00Z';
  const summaryDayEastern = '2026-01-03';
  const obsIso = '2026-01-03T12:00:00Z';

  const curClient = {
    async getCurrent() {
      return makeDavisCurrentPayload(Math.floor(Date.parse('2026-01-04T00:00:00Z') / 1000));
    },
  };
  const recoveryCurrentClient = {
    async getCurrent() {
      return makeDavisCurrentPayload(Math.floor(Date.parse('2026-01-04T00:25:00Z') / 1000));
    },
  };

  const sampleTimestampsMs = [
    Date.parse('2026-01-02T12:00:00Z'),
    Date.parse('2026-01-02T12:05:00Z'),
    Date.parse('2026-01-02T12:10:00Z'),
    Date.parse('2026-01-03T12:00:00Z'),
    Date.parse('2026-01-03T12:05:00Z'),
    Date.parse('2026-01-03T12:10:00Z'),
  ];
  let historicCalls = 0;
  const archClient = {
    async getHistoric(startIso, endIso) {
      historicCalls += 1;
      const startMs = Date.parse(startIso);
      const endMs = Date.parse(endIso);
      const tsList = sampleTimestampsMs
        .filter(ms => ms > startMs && ms <= endMs)
        .map(ms => Math.floor(ms / 1000));
      const windAvg = historicCalls >= 3 ? 22 : 12;
      return makeDavisHistoricPayload(tsList, windAvg);
    },
  };

  const life = await exerciseWeatherLinkLifecycle({
    router,
    station: 'harbor-weather-north',
    currentClient: curClient,
    recoveryCurrentClient,
    archiveClient: archClient,
    synthetic: true,
    backfillStartIso,
    backfillEndIso,
    nowIso,
    summaryDayEastern,
  });
  assert.ok(life.currentInserted >= 1);
  assert.equal(life.checkpointPresent, true);
  assert.equal(life.partialBackfill.windows_completed, 1);
  assert.equal(life.resumedBackfill.ok, true);
  assert.ok(life.reconcile.revised >= 1);
  assert.ok(life.rebuiltSummariesCount >= 1);
  assert.ok(life.gapsCount >= 1);
  assert.equal(life.staleStatus, 'stale');
  assert.equal(life.failHealthStatus, 'provider_failure');
  assert.equal(life.failRetainedLastGood, true);
  assert.equal(life.recoveryStatus, 'fresh');
  assert.ok(life.offlineHistoryCount >= 1);
  assert.equal(life.offlineSummaryCount, 1);
  assert.match(life.offlineExportSha256, /^[0-9a-f]{64}$/);
  assert.equal(life.backupRestoredCount, life.storeCount);

  const replay = await runWeatherLinkStormReplay({
    router,
    station: 'harbor-weather-north',
    startIso: backfillStartIso,
    endIso: backfillEndIso,
    kpvcSeries: [{ observed_at: obsIso, values: { temp_f: 59.0, wind_speed_kt: 14.0 } }],
    pvhm3Series: [{ observed_at: obsIso, stage_ft_mllw: 7.86 }],
    coopsAstronomicalSeries: [{ observed_at: obsIso, predicted_ft_mllw: 7.623 }],
  });
  assert.ok(replay.timeline.length >= 1);
  assert.ok(replay.gaps.length >= 1);
  const alignedRow = replay.timeline.find(r => r.utc === obsIso);
  assert.ok(alignedRow);
  assert.equal(alignedRow.weatherlink.synthetic, true);
  assert.equal(alignedRow.noaa_pvhm3_mllw.datum, 'MLLW');
  assert.match(alignedRow.eastern, /EST \(-05:00\)$/);
});
