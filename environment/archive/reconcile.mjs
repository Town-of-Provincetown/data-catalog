/**
 * Hourly overlap reconciliation and nightly gap audit for WeatherLink archive (#133).
 */

import { formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';
import { mapHistoricPayload } from './mapper.mjs';

export async function reconcileRecentArchive({
  client,
  store,
  station = 'harbor-weather',
  now = new Date(),
  overlapSeconds = 7200,
  mode = 'live',
  defaultIntervalS = null,
} = {}) {
  const nowMs = now instanceof Date ? now.getTime() : parseUtcMs(now);
  const nowIso = formatUtcIso(nowMs);
  const startIso = formatUtcIso(nowMs - overlapSeconds * 1000);
  const payload = await client.getHistoric(startIso, nowIso);
  const rows = mapHistoricPayload(payload, {
    station,
    retrievedAt: nowIso,
    mode,
    defaultIntervalS,
  });
  const batch = rows.length
    ? await store.putBatch(rows)
    : { inserted: 0, revised: 0, unchanged: 0, affected_ranges: [] };

  await store.setCheckpoint?.(`weatherlink-reconcile-${station}`, {
    station,
    window_start: startIso,
    window_end: nowIso,
    batch,
    updated_at: nowIso,
  });

  return {
    ok: true,
    station,
    window_start: startIso,
    window_end: nowIso,
    ...batch,
  };
}

export async function auditArchiveGaps({
  store,
  station = 'harbor-weather',
  startIso,
  endIso,
  expectedStepSeconds = 300,
  maxRecoverableAgeDays = 30,
  now = new Date(),
} = {}) {
  const nowMs = now instanceof Date ? now.getTime() : parseUtcMs(now);
  const cutoffMs = nowMs - maxRecoverableAgeDays * 86400 * 1000;
  const note = await store.getCoverageNote?.(station);

  let cursor = null;
  const distinctObsMs = new Set();
  do {
    const page = await store.range({
      station,
      start: startIso,
      end: endIso,
      kind: 'archive',
      cursor,
      limit: 5000,
    });
    for (const row of page.rows) {
      distinctObsMs.add(parseUtcMs(row.observed_at));
    }
    cursor = page.next_cursor;
  } while (cursor);

  const sorted = Array.from(distinctObsMs).sort((a, b) => a - b);
  const startMs = parseUtcMs(startIso);
  const endMs = parseUtcMs(endIso);
  const missing_periods = [];
  const unrecoverable_gaps = [...(note?.unrecoverable_gaps || [])];

  const classify = (gStartMs, gEndMs) => {
    const missingCount = Math.max(1, Math.floor((gEndMs - gStartMs) / 1000 / expectedStepSeconds) - 1);
    const entry = {
      start: formatUtcIso(gStartMs),
      end: formatUtcIso(gEndMs),
      missing_intervals: missingCount,
    };
    if (gEndMs < cutoffMs) {
      unrecoverable_gaps.push({ ...entry, reason: 'exceeds_provider_recovery_horizon' });
    } else {
      missing_periods.push({ ...entry, reason: 'missing_upstream_intervals' });
    }
  };

  for (let i = 1; i < sorted.length; i += 1) {
    const diffS = Math.floor((sorted[i] - sorted[i - 1]) / 1000);
    if (diffS > expectedStepSeconds) {
      classify(sorted[i - 1], sorted[i]);
    }
  }

  const totalS = Math.floor((endMs - startMs) / 1000);
  const expected_count = Math.max(0, Math.floor(totalS / expectedStepSeconds));
  return {
    station,
    audited_at: formatUtcIso(nowMs),
    window: { start: startIso, end: endIso },
    earliest_at: sorted.length ? formatUtcIso(sorted[0]) : null,
    latest_at: sorted.length ? formatUtcIso(sorted[sorted.length - 1]) : null,
    expected_count,
    observed_count: sorted.length,
    missing_periods,
    unrecoverable_gaps,
    history_status: note?.history_status ?? 'available',
  };
}
