import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { buildWeatherlinkObservation } from '../contract/contract.mjs';
import { ArchiveMemoryStore } from './memory_store.mjs';
import { WeatherLinkPgStore } from './pg_store.mjs';
import { mapHistoricPayload } from './mapper.mjs';
import { chunkHistoricWindows, runHistoricBackfill } from './backfill.mjs';
import { auditArchiveGaps, reconcileRecentArchive } from './reconcile.mjs';
import { getHistoryRange, getMonthlyExport } from './handler.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CORRECTION_FIXTURE = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'fixtures', 'correction_fixture.json'), 'utf8')
);

function makeDavisHistoricPayload({ tsList, intervalS = 300, includePrivate = false } = {}) {
  return {
    sensors: [
      {
        sensor_type: 45,
        data: tsList.map((ts, idx) => ({
          ts,
          arch_int: intervalS,
          wind_speed_avg: 10 + idx,
          wind_speed_hi: 14 + idx,
          wind_dir_of_prevail: 350,
          temp_avg: 36.0 + idx * 0.5,
          temp_hi: 36.5 + idx * 0.5,
          temp_lo: 35.5 + idx * 0.5,
          hum_last: 78,
          dew_point_out: 30.0,
          rainfall_clicks: 2,
          rain_size: 1, // 0.01 in/click -> 0.02 in
          rain_rate_hi_in: 0.24,
          solar_rad: 100,
          uv_index: 1,
          ...(includePrivate
            ? {
                station_id: 'private-station-999',
                did: 'private-did-888',
                trans_battery_flag: 0,
                rx_state: -75,
              }
            : {}),
        })),
      },
      {
        sensor_type: 242,
        data: tsList.map(ts => ({
          ts,
          arch_int: intervalS,
          bar_sea_level: 30.02,
          bar_absolute: 29.99,
        })),
      },
    ],
  };
}

test('Keying, idempotent replay, retry timestamp exclusion, station isolation, and synthetic guard', () => {
  const liveStore = new ArchiveMemoryStore({ mode: 'live' });
  const testStore = new ArchiveMemoryStore({ mode: 'test' });

  // Synthetic rows rejected in production/live mode
  assert.throws(
    () => liveStore.putBatch(CORRECTION_FIXTURE.initial_rows),
    /Synthetic or simulated observation rejected/
  );

  // Live row persists cleanly; retry with newer retrieved_at is unchanged (digest ignores retrieved_at)
  const payload = makeDavisHistoricPayload({ tsList: [1767225900], intervalS: 300, includePrivate: true });
  const rows1 = mapHistoricPayload(payload, { retrievedAt: '2026-01-01T00:06:00Z', mode: 'live' });
  assert.equal(rows1[0].window_start_at, '2025-12-31T23:55:00Z'.replace('23:55:00Z', '00:00:00Z').replace('2025-12-31', '2026-01-01'));
  assert.equal(rows1[0].observed_at, '2026-01-01T00:05:00Z');
  assert.equal(rows1[0].window_start_at, '2026-01-01T00:00:00Z');
  assert.equal(rows1[0].window_end_at, '2026-01-01T00:05:00Z');
  assert.equal(rows1[0].values.rain_in, 0.02);
  // Staff-only and restricted fields stripped before storage
  assert.equal('station_id' in rows1[0].values, false);
  assert.equal('battery_status' in rows1[0].values, false);
  assert.equal('rx_state' in rows1[0].values, false);

  const firstRes = liveStore.putBatch(rows1);
  assert.equal(firstRes.inserted, 2);
  assert.equal(firstRes.affected_ranges[0].station, 'harbor-weather');

  const retryRows = mapHistoricPayload(payload, { retrievedAt: '2026-01-01T02:00:00Z', mode: 'live' });
  const retryRes = liveStore.putBatch(retryRows);
  assert.equal(retryRes.unchanged, 2);
  assert.equal(retryRes.inserted, 0);
  assert.equal(liveStore.revisionsFor(rows1[0])[0].first_retrieved_at, '2026-01-01T00:06:00Z');

  // Station isolation: writing to harbor-east-synthetic never leaks into harbor-weather range
  const otherRow = buildWeatherlinkObservation({
    station: 'harbor-east-synthetic',
    sensor: 'outdoor',
    kind: 'archive',
    observedAt: '2026-01-15T05:10:00Z',
    retrievedAt: '2026-01-15T05:11:00Z',
    intervalS: 300,
    values: { wind_speed_kt: 20.0, temp_f: 33.0 },
    synthetic: true,
  });
  testStore.putBatch([...CORRECTION_FIXTURE.initial_rows, otherRow]);
  const hw = testStore.range({
    station: 'harbor-weather',
    start: '2026-01-15T00:00:00Z',
    end: '2026-01-16T00:00:00Z',
    kind: 'archive',
  });
  assert.equal(hw.rows.length, 3);
  assert.ok(hw.rows.every(r => r.station === 'harbor-weather'));
});

test('15-minute interval-end semantics, <=24h windowing, interruption/resume, adjacent boundaries, and inaccessible history', async () => {
  // Verify <=24h chunking across 36h span -> 2 windows (24h + 12h)
  const chunks = chunkHistoricWindows('2026-01-01T00:00:00Z', '2026-01-02T12:00:00Z');
  assert.equal(chunks.length, 2);
  assert.equal(chunks[0].start, '2026-01-01T00:00:00Z');
  assert.equal(chunks[0].end, '2026-01-02T00:00:00Z');
  assert.equal(chunks[1].start, '2026-01-02T00:00:00Z');
  assert.equal(chunks[1].end, '2026-01-02T12:00:00Z');

  // 15-minute archive interval case (900s) + interruption & resume + duplicate window import
  const store = new ArchiveMemoryStore({ mode: 'live' });
  const t0 = Date.parse('2026-01-01T00:15:00Z') / 1000;
  const t1 = Date.parse('2026-01-01T00:30:00Z') / 1000;
  const t2 = Date.parse('2026-01-02T00:15:00Z') / 1000;
  const fetchedWindows = [];
  const client = {
    async getHistoric(s, e) {
      fetchedWindows.push([s, e]);
      if (s === '2026-01-01T00:00:00Z') {
        return makeDavisHistoricPayload({ tsList: [t0, t1], intervalS: 900 });
      }
      return makeDavisHistoricPayload({ tsList: [t2], intervalS: 900 });
    },
  };

  // Interruption after 1 window
  const interrupted = await runHistoricBackfill({
    client,
    store,
    station: 'harbor-weather',
    startIso: '2026-01-01T00:00:00Z',
    endIso: '2026-01-02T12:00:00Z',
    stopAfterWindows: 1,
    expectedStepSeconds: 900,
    now: new Date('2026-01-03T00:00:00Z'),
  });
  assert.equal(interrupted.status, 'interrupted');
  assert.equal(interrupted.windows_completed, 1);

  // Resume from checkpoint completes only window 2
  const resumed = await runHistoricBackfill({
    client,
    store,
    station: 'harbor-weather',
    startIso: '2026-01-01T00:00:00Z',
    endIso: '2026-01-02T12:00:00Z',
    expectedStepSeconds: 900,
    now: new Date('2026-01-03T00:05:00Z'),
  });
  assert.equal(resumed.ok, true);
  assert.equal(resumed.status, 'completed');
  assert.equal(resumed.windows_completed, 1);
  assert.equal(fetchedWindows.length, 2);
  assert.equal(resumed.earliest_at, '2026-01-01T00:15:00Z');
  assert.ok(resumed.missing_periods.length >= 1);

  // Verify 15-minute window bounds and adjacent (start, end] boundary exclusivity
  const boundary1 = await getHistoryRange({
    store,
    station: 'harbor-weather',
    start: '2026-01-01T00:00:00Z',
    end: '2026-01-01T00:15:00Z',
    expectedStepSeconds: 900,
  });
  assert.equal(boundary1.rows.length, 2); // outdoor + barometer at 00:15Z
  assert.equal(boundary1.rows[0].interval_s, 900);
  assert.equal(boundary1.rows[0].window_start_at, '2026-01-01T00:00:00Z');
  assert.equal(boundary1.rows[0].window_end_at, '2026-01-01T00:15:00Z');

  const boundary2 = await getHistoryRange({
    store,
    station: 'harbor-weather',
    start: '2026-01-01T00:15:00Z',
    end: '2026-01-01T00:30:00Z',
    expectedStepSeconds: 900,
  });
  // 00:15Z excluded from second adjacent window because bounds are (start, end]
  assert.equal(boundary2.rows.length, 2);
  assert.equal(boundary2.rows[0].observed_at, '2026-01-01T00:30:00Z');

  // If history is inaccessible (403), mark earlier coverage unavailable while keeping current snapshots intact
  const currentRow = buildWeatherlinkObservation({
    station: 'harbor-weather',
    sensor: 'outdoor',
    kind: 'current',
    observedAt: '2026-01-04T00:00:00Z',
    retrievedAt: '2026-01-04T00:01:00Z',
    intervalS: 0,
    values: { wind_speed_kt: 12.0, temp_f: 38.0 },
    synthetic: false,
  });
  store.putBatch([currentRow]);
  const inaccessibleClient = {
    async getHistoric() {
      throw new Error('Davis WeatherLink HTTP 403 for /historic/st');
    },
  };
  const noHist = await runHistoricBackfill({
    client: inaccessibleClient,
    store,
    station: 'harbor-weather',
    startIso: '2025-12-01T00:00:00Z',
    endIso: '2025-12-02T00:00:00Z',
    resume: false,
  });
  assert.equal(noHist.status, 'history_inaccessible');
  assert.equal(noHist.history_status, 'unavailable');
  assert.equal(store.latest('harbor-weather', 'current').outdoor.observation.values.wind_speed_kt, 12.0);
});

test('Reconciliation, late corrections, gap audit, pagination, monthly exports, and offline backup/restore', async () => {
  const store = new ArchiveMemoryStore({ mode: 'test' });
  store.putBatch(CORRECTION_FIXTURE.initial_rows);

  // Hourly reconcile applies Davis late correction while preserving first_retrieved_at
  const rec = await reconcileRecentArchive({
    client: {
      async getHistoric() {
        return CORRECTION_FIXTURE.davis_correction_payload;
      },
    },
    store,
    station: 'harbor-weather',
    now: new Date('2026-01-15T06:05:00Z'),
    mode: 'test',
  });
  assert.equal(rec.revised, 1);

  const corrected = store.range({
    station: 'harbor-weather',
    start: '2026-01-15T05:05:00Z',
    end: '2026-01-15T05:10:00Z',
    kind: 'archive',
  });
  const outdoor = corrected.rows.find(r => r.sensor === 'outdoor');
  assert.equal(outdoor.values.rain_in, 0.14);
  assert.equal(outdoor.revision_num, 2);
  assert.equal(outdoor.first_retrieved_at, '2026-01-15T05:11:00Z');
  assert.equal(store.revisionsFor(outdoor).length, 2);

  // Older stale correction with earlier provider_revised_at cannot overwrite newer revision
  const staleRes = store.putBatch([
    {
      ...CORRECTION_FIXTURE.correction_rows[0],
      provider_revised_at: '2026-01-15T05:12:00Z',
      values: { ...CORRECTION_FIXTURE.correction_rows[0].values, rain_in: 0.99 },
    },
  ]);
  assert.equal(staleRes.unchanged, 1);

  // Pagination across small page size
  const page1 = await getHistoryRange({
    store,
    station: 'harbor-weather',
    start: '2026-01-15T00:00:00Z',
    end: '2026-01-16T00:00:00Z',
    limit: 2,
  });
  assert.equal(page1.rows.length, 2);
  assert.ok(page1.next_cursor);
  const page2 = await getHistoryRange({
    store,
    station: 'harbor-weather',
    start: '2026-01-15T00:00:00Z',
    end: '2026-01-16T00:00:00Z',
    cursor: page1.next_cursor,
    limit: 2,
  });
  assert.equal(page2.rows.length, 1);
  assert.equal(page2.next_cursor, null);

  // Nightly gap audit
  const gapAudit = await auditArchiveGaps({
    store,
    station: 'harbor-weather',
    startIso: '2025-11-01T00:00:00Z',
    endIso: '2026-01-16T00:00:00Z',
    now: new Date('2026-01-16T00:00:00Z'),
  });
  assert.equal(gapAudit.earliest_at, '2026-01-15T05:05:00Z');

  // Monthly CSV and JSON exports + SHA-256 manifest + public field allowlist
  const jsonExp = await getMonthlyExport({
    store,
    station: 'harbor-weather',
    yearMonth: '2026-01',
    format: 'json',
  });
  const csvExp = await getMonthlyExport({
    store,
    station: 'harbor-weather',
    yearMonth: '2026-01',
    format: 'csv',
  });
  assert.equal(
    crypto.createHash('sha256').update(jsonExp.exported.content, 'utf8').digest('hex'),
    jsonExp.exported.sha256
  );
  assert.equal(csvExp.manifest.files[0].sha256, csvExp.exported.sha256);
  assert.doesNotMatch(csvExp.exported.content, /station_id|battery_status|rx_state/);
  assert.match(csvExp.exported.content, /Town of Provincetown via Davis WeatherLink/);

  // Independent backup & restore into empty store with Davis completely offline
  const backup = store.exportBackup({ exportedAt: '2026-01-16T02:00:00Z' });
  const restored = ArchiveMemoryStore.restoreFromBackup(backup, { mode: 'test' });
  assert.equal(restored.count('harbor-weather', 'archive'), store.count('harbor-weather', 'archive'));
  const restoredQuery = await getHistoryRange({
    store: restored,
    station: 'harbor-weather',
    start: '2026-01-15T00:00:00Z',
    end: '2026-01-16T00:00:00Z',
  });
  assert.equal(restoredQuery.rows.find(r => r.observed_at === '2026-01-15T05:10:00Z' && r.sensor === 'outdoor').values.rain_in, 0.14);
  assert.equal(restored.revisionsFor(outdoor).length, 2);

  // WeatherLinkPgStore SQL parameter contract check with mock tx runner
  const queries = [];
  const pgStore = new WeatherLinkPgStore({
    mode: 'test',
    db: {
      async withTransaction(fn) {
        return fn(this);
      },
      async query(sql, params) {
        queries.push({ sql, params });
        if (sql.includes('INSERT INTO obs_series')) return { rows: [{ series_id: 42 }] };
        if (sql.includes('SELECT revision_num')) return { rows: [] };
        return { rows: [] };
      },
    },
  });
  const pgRes = await pgStore.putBatch([CORRECTION_FIXTURE.initial_rows[0]]);
  assert.equal(pgRes.inserted, 1);
  assert.ok(queries.some(q => q.sql.includes('INSERT INTO obs_revisions')));
});

test('maps WeatherLink Console (structure 24) archive field names', () => {
  // Synthetic values. Console archives name these fields differently from older loggers.
  const payload = {
    synthetic: true,
    sensors: [
      {
        sensor_type: 37,
        data_structure_type: 24,
        data: [
          {
            ts: 1768453800,
            arch_int: 900,
            wind_speed_avg: 10,
            wind_speed_hi: 20,
            wind_dir_of_prevail: 180,
            wind_speed_hi_dir: 225,
            temp_avg: 50,
            temp_last: 49,
            hum_last: 80,
            dew_point_last: 44.1,
            solar_rad_avg: 120,
            uv_index_avg: 1.5,
            rainfall_in: 0,
            rain_rate_hi_in: 0,
          },
        ],
      },
    ],
  };
  const [row] = mapHistoricPayload(payload, {
    retrievedAt: '2026-01-15T06:00:00Z',
    mode: 'test',
    synthetic: true,
  });
  assert.equal(row.interval_s, 900);
  assert.equal(row.values.wind_gust_from_deg_true, 225);
  assert.equal(row.values.dew_point_f, 44.1);
  assert.equal(row.values.solar_wm2, 120);
  assert.equal(row.values.uv_index, 1.5);
});
