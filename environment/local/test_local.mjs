/**
 * Tests for #136 WeatherLink local collection compatibility gate, disabled-by-default collector, fallback, and archive exclusion.
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { evaluateLocalCompatibility } from './compatibility.mjs';
import { WeatherLinkLocalCollector, mapLocalPayloadToObservations } from './collector.mjs';
import { excludeLocalFromArchiveAndSummary, resolveWithCloudFallback } from './fallback.mjs';

test('Check 1 returns No-Go / pilot-not-run when only outdoor suite or console exists without LAN host', () => {
  const res = evaluateLocalCompatibility({
    receiverModel: 'weatherlink-console-only',
    outdoorSensorSuiteOnly: true,
    localApiReachable: false,
    approvedSameNetworkHost: false,
  });
  assert.equal(res.compatible, false);
  assert.equal(res.recommendation, 'No-Go');
  assert.equal(res.pilot_status, 'pilot-not-run');
  assert.ok(res.blockers.length >= 2);
  assert.ok(res.storage_estimate.udp_mib_per_year > res.storage_estimate.http_mib_per_year);
});

test('Local collector stays disabled by default and never touches outbound or Town links', async () => {
  const col = new WeatherLinkLocalCollector();
  assert.equal(col.enabled, false);
  const res = col.ingestSample({ data: { ts: 1765778400, conditions: [] } });
  assert.equal(res.status, 'disabled');
  const flushed = await col.flushOutbound({ authToken: 'ignored' });
  assert.equal(flushed.sent, 0);
  assert.equal(flushed.skipped, true);
});

test('Compatible local payloads strip private fields, enforce bounded buffer, fall back cleanly, and stay out of #133/#134', async () => {
  const probe = {
    receiverModel: 'weatherlink-live-6100',
    localApiReachable: true,
    approvedSameNetworkHost: true,
  };
  const col = new WeatherLinkLocalCollector({ enabled: true, maxBuffer: 2, compatibilityProbe: probe });

  const fixturePayload = {
    data: {
      did: '001D0A714122',
      ts: 1765778400,
      conditions: [
        {
          lsid: 999999,
          tx_id: 1,
          rx_state: 0,
          wind_speed_last: 10,
          wind_dir_last: 210,
          wind_speed_hi_last_2_min: 15,
          temp: 40.5,
          hum: 72,
          rainfall_last_15_min: 2,
          bar_sea_level: 29.85,
        },
      ],
    },
  };

  const r = col.ingestSample(fixturePayload, {
    retrievedAt: '2026-12-15T06:00:02Z',
    synthetic: true,
    mode: 'udp_2_5s',
  });
  assert.equal(r.status, 'buffered');
  assert.equal(r.rows.length, 2);
  assert.equal(r.rows[0].kind, 'local');
  assert.equal(r.rows[0].values.did, undefined);
  assert.equal(r.rows[0].values.lsid, undefined);
  assert.equal(r.rows[0].values.rx_state, undefined);

  // Bounded eviction works under overflow
  col.ingestSample(fixturePayload, { retrievedAt: '2026-12-15T06:00:05Z', synthetic: true, mode: 'udp_2_5s' });
  assert.equal(col.buffer.length, 2);
  assert.equal(col.droppedCount, 2);

  // Cloud fallback when local expires, stale when both expire, reject out-of-order recovery
  const cloudFresh = {
    kind: 'current',
    observed_at: '2026-12-15T06:00:00Z',
    expires_at: '2026-12-15T06:15:00Z',
    values: { wind_speed_kt: 9.0 },
  };
  const fb = resolveWithCloudFallback({
    localRow: r.rows[0],
    cloudRow: cloudFresh,
    localEnabled: true,
    nowUtc: '2026-12-15T06:05:00Z', // local 300s > 30s stale; cloud fresh
  });
  assert.equal(fb.source_mode, 'cloud_fallback');
  assert.equal(fb.status, 'fresh');

  const bothStale = resolveWithCloudFallback({
    localRow: r.rows[0],
    cloudRow: cloudFresh,
    localEnabled: true,
    nowUtc: '2026-12-15T06:20:00Z',
  });
  assert.equal(bothStale.source_mode, 'expired');
  assert.equal(bothStale.status, 'stale');

  const outOfOrder = resolveWithCloudFallback({
    localRow: r.rows[0],
    cloudRow: null,
    localEnabled: true,
    nowUtc: '2026-12-15T06:05:00Z',
    previousAcceptedAtUtc: '2026-12-15T06:04:00Z',
  });
  assert.equal(outOfOrder.source_mode, 'rejected_out_of_order');

  // Exclude kind='local' from #133 archive stats & #134 summary totals, and restore disabled cleanly
  const archiveOnly = excludeLocalFromArchiveAndSummary([...r.rows, { kind: 'archive', observed_at: '2026-12-15T06:00:00Z' }]);
  assert.equal(archiveOnly.length, 1);
  assert.equal(archiveOnly[0].kind, 'archive');

  col.setEnabled(false);
  assert.equal(col.ingestSample(fixturePayload).status, 'disabled');
});
