import assert from 'node:assert/strict';
import test from 'node:test';

import { collectCurrentOnce } from '../current/collector.mjs';
import { runLiveArchive } from './cli.mjs';
import { mapHistoricPayload } from './mapper.mjs';
import { openWeatherLinkStore } from './pg_db.mjs';

// A migrated scratch database. This test writes rows for its own station only.
const dsn = process.env.OBS_TEST_DATABASE_URL;
const station = 'pg-worker-test';

const outdoor = ts => ({
  ts, arch_int: 900, wind_speed_avg: 10, wind_speed_hi: 20, wind_dir_of_prevail: 180, wind_speed_hi_dir: 225,
  temp_avg: 50, temp_hi: 51, temp_lo: 49, hum_last: 80, dew_point_last: 44, rainfall_in: 0, rain_rate_hi_in: 0,
});

test('skips Console indoor and equipment records, including those without an interval', () => {
  const rows = mapHistoricPayload(
    { sensors: [{ data: [outdoor(1781000100)] }, { data: [{ ts: 1781000100, battery_voltage: 4100 }] }, { data: [{ ts: 1781000100, temp_in_last: 70 }] }] },
    { retrievedAt: '2026-06-09T11:00:00Z' }
  );
  assert.equal(rows.length, 1);
  assert.equal(rows[0].quality, 'ok');
});

test('a live run without a database stops', async () => {
  await assert.rejects(openWeatherLinkStore({ dsn: '' }), /OBS_DB_WRITE_URL/);
});

test('live workers store readings, resume after downtime and keep the last good reading', { skip: !dsn }, async () => {
  const { store, close } = await openWeatherLinkStore({ dsn });
  try {
    await store.db.query('DELETE FROM obs_revisions USING obs_series s WHERE s.series_id = obs_revisions.series_id AND s.station = $1', [station]);
    await store.db.query('DELETE FROM obs_checkpoints WHERE job_key LIKE $1', [`%${station}`]);
    const client = {
      windows: [],
      async getHistoric(start, end) {
        this.windows.push([start, end]);
        const data = [];
        for (let ts = Math.floor(Date.parse(start) / 900000) * 900 + 900; ts <= Date.parse(end) / 1000; ts += 900) data.push(outdoor(ts));
        return { sensors: [{ data }] };
      },
      async getCurrent() {
        return { sensors: [{ data: [{ ts: Date.parse('2026-06-10T00:00:00Z') / 1000, wind_speed_last: 5, temp: 60 }] }] };
      },
    };
    const first = await runLiveArchive({ client, store, station, now: new Date('2026-06-08T00:00:00Z') });
    assert.equal(first.backfill.inserted, 96);
    client.windows = [];
    // Two days of downtime: the next run starts where the last run stopped.
    const second = await runLiveArchive({ client, store, station, now: new Date('2026-06-10T00:00:00Z') });
    assert.equal(client.windows[0][0], '2026-06-08T00:00:00Z');
    assert.equal(second.backfill.inserted, 192);
    assert.equal(second.reconcile.inserted + second.reconcile.revised, 0);

    const now = new Date('2026-06-10T00:01:00Z');
    const good = await collectCurrentOnce({ client, store, station, now });
    assert.equal(good.batch.inserted, 1);
    await store.recordHealthEvent(good.health);
    const down = { getCurrent: async () => { throw new Error('unreachable'); } };
    const bad = await collectCurrentOnce({ client: down, store, station, now, priorHealth: await store.latestHealthEvent('weather.observed-harbor') });
    assert.equal(bad.health.status, 'provider_failure');
    assert.equal(bad.health.retained_last_good, true);
    assert.equal((await store.latest(station)).outdoor.observation.observed_at, '2026-06-10T00:00:00Z');
  } finally {
    await close();
  }
});
