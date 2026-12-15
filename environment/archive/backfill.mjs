/**
 * Bounded <=24h checkpointed WeatherLink historic backfill (#133).
 * Uses injected getHistoric(startIso, endIso) from #132 and store.putBatch() from #133.
 * Gracefully records history_inaccessible if provider tier denies historic endpoints.
 */

import { formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';
import { mapHistoricPayload } from './mapper.mjs';

export const MAX_DAVIS_HISTORIC_WINDOW_S = 86400; // 24 hours per Davis v2 size-limits

export function chunkHistoricWindows(startIso, endIso, maxWindowSeconds = MAX_DAVIS_HISTORIC_WINDOW_S) {
  if (!Number.isInteger(maxWindowSeconds) || maxWindowSeconds <= 0 || maxWindowSeconds > MAX_DAVIS_HISTORIC_WINDOW_S) {
    throw new Error(`maxWindowSeconds must be between 1 and ${MAX_DAVIS_HISTORIC_WINDOW_S}`);
  }
  const startMs = parseUtcMs(startIso);
  const endMs = parseUtcMs(endIso);
  if (endMs <= startMs) {
    throw new Error('Backfill endIso must be strictly after startIso');
  }
  const stepMs = maxWindowSeconds * 1000;
  const windows = [];
  for (let cur = startMs; cur < endMs; cur += stepMs) {
    const next = Math.min(cur + stepMs, endMs);
    windows.push({
      start: formatUtcIso(cur),
      end: formatUtcIso(next),
    });
  }
  return windows;
}

export async function runHistoricBackfill({
  client,
  store,
  station = 'harbor-weather',
  startIso,
  endIso,
  resume = true,
  mode = 'live',
  now = new Date(),
  maxWindowSeconds = MAX_DAVIS_HISTORIC_WINDOW_S,
  defaultIntervalS = null,
  expectedStepSeconds = 300,
  stopAfterWindows = null,
} = {}) {
  const checkpointKey = `weatherlink-backfill-${station}`;
  const prior = resume ? await store.getCheckpoint?.(checkpointKey) : null;
  let effectiveStart = startIso;
  if (prior?.last_completed_end && parseUtcMs(prior.last_completed_end) >= parseUtcMs(startIso)) {
    if (parseUtcMs(prior.last_completed_end) >= parseUtcMs(endIso)) {
      const existingRange = await store.range({
        station,
        start: startIso,
        end: endIso,
        kind: 'archive',
        expectedStepSeconds,
      });
      return {
        ok: true,
        status: 'already_completed',
        windows_completed: 0,
        inserted: 0,
        revised: 0,
        unchanged: 0,
        affected_ranges: [],
        earliest_at: store.earliestRecordAt?.(station, 'archive') ?? existingRange.coverage.earliest_at,
        missing_periods: existingRange.coverage.gaps,
        unrecoverable_gaps: prior.unrecoverable_gaps || [],
        history_status: 'available',
      };
    }
    effectiveStart = prior.last_completed_end;
  }

  const windows = chunkHistoricWindows(effectiveStart, endIso, maxWindowSeconds);
  const nowIso = formatUtcIso(now instanceof Date ? now.getTime() : parseUtcMs(now));
  let windowsCompleted = 0;
  let inserted = 0;
  let revised = 0;
  let unchanged = 0;
  const unrecoverableGaps = [...(prior?.unrecoverable_gaps || [])];
  let allRanges = [];

  for (const win of windows) {
    if (stopAfterWindows !== null && windowsCompleted >= stopAfterWindows) {
      return {
        ok: false,
        status: 'interrupted',
        windows_completed: windowsCompleted,
        inserted,
        revised,
        unchanged,
        affected_ranges: allRanges,
        earliest_at: store.earliestRecordAt?.(station, 'archive') ?? null,
        missing_periods: [],
        unrecoverable_gaps: unrecoverableGaps,
        history_status: 'partial_interrupted',
        next_resume_from: win.start,
      };
    }

    let raw;
    try {
      raw = await client.getHistoric(win.start, win.end);
    } catch (err) {
      const msg = String(err?.message || '');
      const inaccessible = /HTTP 40[13]|HISTORY_INACCESSIBLE|subscription/i.test(msg);
      if (inaccessible) {
        unrecoverableGaps.push({
          start: win.start,
          end: endIso,
          reason: 'history_endpoint_inaccessible',
        });
        await store.setCoverageNote?.(station, {
          history_status: 'unavailable',
          reason: 'History endpoint inaccessible; snapshots continue',
          checked_at: nowIso,
          unrecoverable_gaps: unrecoverableGaps,
        });
        await store.setCheckpoint?.(checkpointKey, {
          station,
          last_completed_end: win.start,
          history_status: 'unavailable',
          unrecoverable_gaps: unrecoverableGaps,
          updated_at: nowIso,
        });
        return {
          ok: false,
          status: 'history_inaccessible',
          windows_completed: windowsCompleted,
          inserted,
          revised,
          unchanged,
          affected_ranges: allRanges,
          earliest_at: store.earliestRecordAt?.(station, 'archive') ?? null,
          missing_periods: [],
          unrecoverable_gaps: unrecoverableGaps,
          history_status: 'unavailable',
        };
      }
      throw err;
    }

    const mapped = mapHistoricPayload(raw, {
      station,
      retrievedAt: nowIso,
      mode,
      defaultIntervalS,
    });

    if (mapped.length > 0) {
      const res = await store.putBatch(mapped);
      inserted += res.inserted;
      revised += res.revised;
      unchanged += res.unchanged;
      allRanges.push(...res.affected_ranges);
    }

    windowsCompleted += 1;
    await store.setCheckpoint?.(checkpointKey, {
      station,
      last_completed_end: win.end,
      history_status: 'available',
      unrecoverable_gaps: unrecoverableGaps,
      updated_at: nowIso,
    });
  }

  await store.setCoverageNote?.(station, {
    history_status: 'available',
    checked_at: nowIso,
    unrecoverable_gaps: unrecoverableGaps,
  });

  const fullRange = await store.range({
    station,
    start: startIso,
    end: endIso,
    kind: 'archive',
    limit: 5000,
    expectedStepSeconds,
  });

  return {
    ok: true,
    status: 'completed',
    windows_completed: windowsCompleted,
    inserted,
    revised,
    unchanged,
    affected_ranges: allRanges,
    earliest_at: store.earliestRecordAt?.(station, 'archive') ?? fullRange.coverage.earliest_at,
    missing_periods: fullRange.coverage.gaps,
    unrecoverable_gaps: unrecoverableGaps,
    history_status: 'available',
  };
}
