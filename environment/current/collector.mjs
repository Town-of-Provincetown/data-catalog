/**
 * Scheduled 5-minute WeatherLink current collector (#132).
 * Persists validated batch via store.putBatch before updating latest state and emits #123/#145 health event.
 */

import { checkFreshness, formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';
import { scrubSensitiveText } from './davis_client.mjs';
import { mapCurrentPayload } from './mapper.mjs';

const DEFAULT_MAX_AGE_SECONDS = 900;
const DEFAULT_POLL_INTERVAL_SECONDS = 300;
const MAX_FUTURE_SKEW_SECONDS = 300;

export async function collectCurrentOnce({
  client,
  store,
  station = 'harbor-weather',
  now = new Date(),
  maxAgeSeconds = DEFAULT_MAX_AGE_SECONDS,
  pollIntervalSeconds = DEFAULT_POLL_INTERVAL_SECONDS,
  priorHealth = null,
  latestCache = null,
  mode = 'live',
} = {}) {
  const nowDate = now instanceof Date ? now : new Date(now);
  const nowMs = nowDate.getTime();
  const attemptIso = formatUtcIso(nowMs);
  const nextExpectedIso = formatUtcIso(nowMs + pollIntervalSeconds * 1000);

  let rawPayload;
  try {
    rawPayload = await client.getCurrent();
  } catch (err) {
    const prevSuccess = priorHealth?.last_success ?? null;
    const prevSource = priorHealth?.source_time ?? null;
    const prevExpires = priorHealth?.expires_at ?? null;
    const ageS = prevSource ? Math.max(0, Math.floor((nowMs - parseUtcMs(prevSource)) / 1000)) : null;
    return {
      ok: false,
      batch: { inserted: 0, revised: 0, unchanged: 0, affected_ranges: [] },
      health: {
        version: 1,
        feed_id: 'weather.observed-harbor',
        dataset: 'weather.observed-harbor',
        station,
        provider: 'Town of Provincetown via Davis WeatherLink',
        data_kind: 'observation',
        synthetic: false,
        status: 'provider_failure',
        warning: true,
        source_time: prevSource,
        retrieved_at: priorHealth?.retrieved_at ?? null,
        provider_revised_at: prevSource,
        last_attempt: attemptIso,
        last_success: prevSuccess,
        next_expected_update: nextExpectedIso,
        expires_at: prevExpires,
        age_seconds: ageS,
        max_age_seconds: maxAgeSeconds,
        http_status: null,
        retained_last_good: Boolean(prevSuccess),
        failure_reason: scrubSensitiveText(err?.message || 'Davis API unreachable'),
        affected_consumers: ['weather'],
        checks: { upstream_ok: false, store_persisted: false },
      },
    };
  }

  let mapped;
  try {
    mapped = mapCurrentPayload(rawPayload, {
      station,
      retrievedAt: attemptIso,
      maxAgeSeconds,
      mode,
    });
  } catch (err) {
    return {
      ok: false,
      batch: { inserted: 0, revised: 0, unchanged: 0, affected_ranges: [] },
      health: {
        version: 1,
        feed_id: 'weather.observed-harbor',
        dataset: 'weather.observed-harbor',
        station,
        provider: 'Town of Provincetown via Davis WeatherLink',
        data_kind: 'observation',
        synthetic: false,
        status: 'missing_data',
        warning: true,
        source_time: priorHealth?.source_time ?? null,
        retrieved_at: priorHealth?.retrieved_at ?? null,
        last_attempt: attemptIso,
        last_success: priorHealth?.last_success ?? null,
        next_expected_update: nextExpectedIso,
        expires_at: priorHealth?.expires_at ?? null,
        age_seconds: priorHealth?.age_seconds ?? null,
        max_age_seconds: maxAgeSeconds,
        http_status: 200,
        retained_last_good: Boolean(priorHealth?.last_success),
        failure_reason: scrubSensitiveText(err?.message || 'Invalid WeatherLink payload'),
        affected_consumers: ['weather'],
        checks: { payload_valid: false, store_persisted: false },
      },
    };
  }

  if (!mapped.length) {
    return {
      ok: false,
      batch: { inserted: 0, revised: 0, unchanged: 0, affected_ranges: [] },
      health: {
        version: 1,
        feed_id: 'weather.observed-harbor',
        dataset: 'weather.observed-harbor',
        station,
        provider: 'Town of Provincetown via Davis WeatherLink',
        data_kind: 'observation',
        synthetic: false,
        status: 'missing_data',
        warning: true,
        source_time: priorHealth?.source_time ?? null,
        retrieved_at: priorHealth?.retrieved_at ?? null,
        last_attempt: attemptIso,
        last_success: priorHealth?.last_success ?? null,
        next_expected_update: nextExpectedIso,
        expires_at: priorHealth?.expires_at ?? null,
        age_seconds: priorHealth?.age_seconds ?? null,
        max_age_seconds: maxAgeSeconds,
        http_status: 200,
        retained_last_good: Boolean(priorHealth?.last_success),
        failure_reason: 'Empty sensor data in WeatherLink HTTP 200 response',
        affected_consumers: ['weather'],
        checks: { payload_valid: false, store_persisted: false },
      },
    };
  }

  // Enforce future clock skew check before persistence
  for (const row of mapped) {
    const f = checkFreshness(row.observed_at, {
      now: nowDate,
      expiresAt: row.expires_at,
      maxAgeSeconds,
      maxFutureSkewSeconds: MAX_FUTURE_SKEW_SECONDS,
    });
    if (f.clock_skew_rejected) {
      return {
        ok: false,
        batch: { inserted: 0, revised: 0, unchanged: 0, affected_ranges: [] },
        health: {
          version: 1,
          feed_id: 'weather.observed-harbor',
          dataset: 'weather.observed-harbor',
          station,
          provider: 'Town of Provincetown via Davis WeatherLink',
          data_kind: 'observation',
          synthetic: false,
          status: 'missing_data',
          warning: true,
          source_time: priorHealth?.source_time ?? null,
          retrieved_at: priorHealth?.retrieved_at ?? null,
          last_attempt: attemptIso,
          last_success: priorHealth?.last_success ?? null,
          next_expected_update: nextExpectedIso,
          expires_at: priorHealth?.expires_at ?? null,
          age_seconds: f.age_seconds,
          max_age_seconds: maxAgeSeconds,
          http_status: 200,
          retained_last_good: Boolean(priorHealth?.last_success),
          failure_reason: `Clock skew rejected: ${row.observed_at} exceeds +${MAX_FUTURE_SKEW_SECONDS}s limit`,
          affected_consumers: ['weather'],
          checks: { clock_skew_ok: false, store_persisted: false },
        },
      };
    }
  }

  // Prevent out-of-order regression of cached latest while still persisting historical snapshot
  const existingLatest = await store.latest(station, 'current', { now: nowDate, maxAgeSeconds });

  // Persist validated batch BEFORE updating cached latest
  const batch = await store.putBatch(mapped);

  // Update optional cache only for sensors where observed_at moved forward or equals newest
  if (latestCache && typeof latestCache === 'object') {
    const updatedLatest = await store.latest(station, 'current', { now: nowDate, maxAgeSeconds });
    for (const [sensor, info] of Object.entries(updatedLatest)) {
      const prevObs = existingLatest[sensor]?.observation?.observed_at;
      if (!prevObs || parseUtcMs(info.observation.observed_at) >= parseUtcMs(prevObs)) {
        latestCache[sensor] = info;
      }
    }
  }

  // Build per-sensor health & overall freshness
  const freshMap = await store.latest(station, 'current', { now: nowDate, maxAgeSeconds });
  const sensorHealth = {};
  let anyStale = false;
  let anyPartial = false;
  let newestObsMs = -Infinity;
  let newestObsIso = null;
  let newestExpIso = null;

  for (const [sensor, info] of Object.entries(freshMap)) {
    const f = info.freshness;
    const isPartial = info.observation.quality === 'partial';
    if (f.stale) anyStale = true;
    if (isPartial) anyPartial = true;
    sensorHealth[sensor] = {
      status: f.stale ? 'stale' : isPartial ? 'fresh' : 'fresh',
      observed_at: info.observation.observed_at,
      expires_at: info.observation.expires_at ?? null,
      age_seconds: f.age_seconds,
    };
    const obsMs = parseUtcMs(info.observation.observed_at);
    if (obsMs > newestObsMs) {
      newestObsMs = obsMs;
      newestObsIso = info.observation.observed_at;
      newestExpIso = info.observation.expires_at ?? null;
    }
  }

  const overallAge = newestObsIso ? Math.max(0, Math.floor((nowMs - newestObsMs) / 1000)) : null;
  const status = anyStale ? 'stale' : anyPartial ? 'partial' : 'fresh';

  return {
    ok: true,
    batch,
    health: {
      version: 1,
      feed_id: 'weather.observed-harbor',
      dataset: 'weather.observed-harbor',
      station,
      provider: 'Town of Provincetown via Davis WeatherLink',
      data_kind: 'observation',
      synthetic: false,
      status,
      warning: status !== 'fresh',
      source_time: newestObsIso,
      retrieved_at: attemptIso,
      provider_revised_at: newestObsIso,
      last_attempt: attemptIso,
      last_success: attemptIso,
      next_expected_update: nextExpectedIso,
      expires_at: newestExpIso,
      age_seconds: overallAge,
      max_age_seconds: maxAgeSeconds,
      http_status: 200,
      retained_last_good: anyStale,
      sensor_health: sensorHealth,
      failure_reason: anyStale ? `Observed reading ${newestObsIso} exceeds max age ${maxAgeSeconds}s` : null,
      affected_consumers: ['weather'],
      checks: {
        upstream_ok: true,
        store_persisted: true,
        freshness_ok: !anyStale,
        partial_sensors: anyPartial,
      },
    },
  };
}
