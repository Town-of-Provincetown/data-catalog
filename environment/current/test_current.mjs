import test from 'node:test';
import assert from 'node:assert/strict';

import { MemoryObservationStore } from '../../observations/contract.mjs';
import { DavisWeatherLinkClient } from './davis_client.mjs';
import { collectCurrentOnce } from './collector.mjs';
import { mapCurrentPayload } from './mapper.mjs';
import { getLatestReading } from './handler.mjs';

function makeDavisCurrentPayload(ts, overrides = {}) {
  return {
    sensors: [
      {
        sensor_type: 45,
        data: [
          {
            ts,
            wind_speed_last: 10,
            wind_speed_avg_last_2_min: 9.5,
            wind_speed_avg_last_10_min: 9.0,
            wind_speed_hi_last_10_min: 14.0,
            wind_speed_hi_last_2_min: 12.0,
            wind_dir_last: 350,
            wind_dir_at_hi_speed_last_10_min: 355,
            temp: 36.5,
            hum: 78,
            dew_point: 30.2,
            rain_rate_last_in: 0.0,
            rainfall_day_in: 0.12,
            solar_rad: null,
            uv_index: null,
            station_id: 'redacted-vendor-id',
            trans_battery_flag: 0,
            ...overrides,
          },
        ],
      },
      {
        sensor_type: 242,
        data: [
          {
            ts,
            bar_sea_level: 30.02,
            bar_absolute: 29.99,
            bar_trend: -0.05,
          },
        ],
      },
    ],
  };
}

test('DavisWeatherLinkClient scrubs secrets, converts UTC ISO to epoch, and retries 429/5xx', async () => {
  const seenUrls = [];
  let calls = 0;
  const client = new DavisWeatherLinkClient({
    apiKey: 'secret-key-999',
    apiSecret: 'secret-tok-888',
    stationId: 'st-777',
    backoffMs: [1, 1, 1],
    sleepImpl: async () => {},
    fetchImpl: async url => {
      seenUrls.push(url);
      calls += 1;
      if (calls === 1) {
        return { ok: false, status: 429, headers: new Headers({ 'retry-after': '0' }) };
      }
      if (calls === 2) {
        return { ok: false, status: 503, headers: new Headers() };
      }
      return { ok: true, status: 200, json: async () => makeDavisCurrentPayload(1767225600) };
    },
  });

  const cur = await client.getCurrent();
  assert.equal(cur.sensors.length, 2);
  assert.equal(calls, 3);

  await client.getHistoric('2026-01-01T00:00:00Z', '2026-01-01T06:00:00Z');
  assert.match(seenUrls[3], /start-timestamp=1767225600/);
  assert.match(seenUrls[3], /end-timestamp=1767247200/);

  await assert.rejects(
    () => client.getHistoric('2026-01-01T00:00:00Z', '2026-01-02T01:00:00Z'),
    /24-hour/
  );

  const errClient = new DavisWeatherLinkClient({
    apiKey: 'secret-key-999',
    apiSecret: 'secret-tok-888',
    stationId: 'st-777',
    maxRetries: 0,
    fetchImpl: async () => {
      throw new Error('Failed https://api.weatherlink.com/v2/current/st-777?api-key=secret-key-999');
    },
  });
  await assert.rejects(
    () => errClient.getCurrent(),
    err => {
      assert.doesNotMatch(err.message, /secret-key-999|secret-tok-888|st-777/);
      return true;
    }
  );
});

test('Collector persists before updating latest, rejects failed writes, handles out-of-order, clock skew, stale HTTP 200, outage, and 50 reads cause 0 upstream calls', async () => {
  const store = new MemoryObservationStore({ mode: 'live' });
  const cache = {};
  let upstreamCalls = 0;
  let currentPayload = makeDavisCurrentPayload(1767225600); // 2026-01-01T00:00:00Z

  const client = {
    async getCurrent() {
      upstreamCalls += 1;
      if (currentPayload instanceof Error) throw currentPayload;
      return currentPayload;
    },
  };

  // 1. Healthy poll at 00:01Z
  const r1 = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:01:00Z'),
    latestCache: cache,
  });
  assert.equal(r1.ok, true);
  assert.equal(r1.batch.inserted, 2);
  assert.equal(r1.health.status, 'fresh'); // absent optional solar/UV sensors do not make a reading partial
  assert.equal(upstreamCalls, 1);

  // Confirm restricted/staff-only stripped from stored observation
  assert.equal('station_id' in cache.outdoor.observation.values, false);
  assert.equal('battery_status' in cache.outdoor.observation.values, false);
  assert.equal(cache.outdoor.observation.values.solar_wm2, null);

  // 2. Duplicate poll at 00:03Z counts unchanged and keeps original expiry
  const rDup = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:03:00Z'),
    priorHealth: r1.health,
    latestCache: cache,
  });
  assert.equal(rDup.batch.unchanged, 2);
  assert.equal(cache.outdoor.observation.expires_at, '2026-01-01T00:15:00Z');

  // 3. 50 reads at 00:05Z make ZERO upstream calls; repeated reads do NOT renew expiry
  for (let i = 0; i < 50; i += 1) {
    const view = getLatestReading({
      store,
      now: new Date('2026-01-01T00:05:00Z'),
      cachedLatest: cache,
    });
    assert.equal(view.sensors.outdoor.expires_at, '2026-01-01T00:15:00Z');
    assert.equal(view.sensors.outdoor.age_seconds, 300);
  }
  assert.equal(upstreamCalls, 2);

  // 4. Failed store write leaves cached latest intact
  const failingStore = {
    latest: () => store.latest('harbor-weather', 'current', { now: new Date('2026-01-01T00:06:00Z') }),
    putBatch() {
      throw new Error('DB transaction failed');
    },
  };
  await assert.rejects(
    () =>
      collectCurrentOnce({
        client,
        store: failingStore,
        now: new Date('2026-01-01T00:06:00Z'),
        latestCache: cache,
      }),
    /DB transaction failed/
  );
  assert.equal(cache.outdoor.observation.observed_at, '2026-01-01T00:00:00Z');

  // 5. Out-of-order older timestamp (23:55Z) cannot move latest backward from 00:00Z
  currentPayload = makeDavisCurrentPayload(1767225300, { wind_speed_last: 25 });
  const rOld = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:07:00Z'),
    priorHealth: rDup.health,
    latestCache: cache,
  });
  assert.equal(rOld.ok, true);
  assert.equal(cache.outdoor.observation.observed_at, '2026-01-01T00:00:00Z');

  // 6. Stale HTTP 200 (reading from 00:00Z checked at 00:20Z -> age 1200s > 900s)
  currentPayload = makeDavisCurrentPayload(1767225600);
  const rStale = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:20:00Z'),
    priorHealth: rOld.health,
    latestCache: cache,
  });
  assert.equal(rStale.health.status, 'stale');
  assert.equal(rStale.health.warning, true);
  const staleRead = getLatestReading({ store, now: new Date('2026-01-01T00:20:00Z') });
  assert.equal(staleRead.status, 'stale');

  // 7. Clock skew (> +5m future) rejected as missing_data
  currentPayload = makeDavisCurrentPayload(Math.floor(Date.parse('2026-01-01T00:35:00Z') / 1000));
  const rSkew = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:25:00Z'),
    priorHealth: rStale.health,
    latestCache: cache,
  });
  assert.equal(rSkew.ok, false);
  assert.equal(rSkew.health.status, 'missing_data');

  // 8. Loss of Davis retains last_success and original expiry; recovery restores fresh
  currentPayload = new Error('HTTP 503');
  const rFail = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:30:00Z'),
    priorHealth: rStale.health,
    latestCache: cache,
  });
  assert.equal(rFail.ok, false);
  assert.equal(rFail.health.status, 'provider_failure');
  assert.equal(rFail.health.retained_last_good, true);
  assert.equal(rFail.health.expires_at, '2026-01-01T00:15:00Z');

  currentPayload = makeDavisCurrentPayload(Math.floor(Date.parse('2026-01-01T00:35:00Z') / 1000), {
    solar_rad: 0,
    uv_index: 0,
  });
  const rRec = await collectCurrentOnce({
    client,
    store,
    now: new Date('2026-01-01T00:36:00Z'),
    priorHealth: rFail.health,
    latestCache: cache,
  });
  assert.equal(rRec.ok, true);
  assert.equal(rRec.health.status, 'fresh');
});

test('live current reading maps the Console daily rain field and absent solar/UV sensors', () => {
  const payload = makeDavisCurrentPayload(1767225600);
  const [outdoor] = mapCurrentPayload(payload, { retrievedAt: '2026-01-01T00:01:00Z' });
  assert.equal(outdoor.values.rain_day_cumulative_in, 0.12);
  assert.equal(outdoor.values.solar_wm2, null);
  assert.equal(outdoor.quality, 'ok');
});
