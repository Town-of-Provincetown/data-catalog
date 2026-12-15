/**
 * Read-only WeatherLink latest handler (#132).
 * Computes per-sensor age and expiry at read time from Town storage; makes zero Davis API requests.
 */

import { checkFreshness, formatUtcIso } from '../../observations/contract.mjs';
import { projectByAccessTier } from '../contract/contract.mjs';

const DEFAULT_MAX_AGE_SECONDS = 900;

export function getLatestReading({
  store,
  station = 'harbor-weather',
  now = new Date(),
  maxAgeSeconds = DEFAULT_MAX_AGE_SECONDS,
  cachedLatest = null,
} = {}) {
  const nowDate = now instanceof Date ? now : new Date(now);
  const nowIso = formatUtcIso(nowDate.getTime());
  const rawBySensor = store.latest(station, 'current', { now: nowDate, maxAgeSeconds });

  const sourceMap = Object.keys(rawBySensor).length > 0 ? rawBySensor : cachedLatest || {};
  const sensors = {};
  const statuses = [];

  for (const [sensor, entry] of Object.entries(sourceMap)) {
    const row = projectByAccessTier(entry.observation, 'public');
    // Re-evaluate freshness strictly from observation time (repeated reads never renew expiry)
    const freshness = checkFreshness(row.observed_at, {
      now: nowDate,
      expiresAt: row.expires_at ?? null,
      maxAgeSeconds,
    });
    const effStatus = freshness.clock_skew_rejected
      ? 'unavailable'
      : freshness.stale
        ? 'stale'
        : row.quality === 'partial'
          ? 'partial'
          : 'fresh';
    statuses.push(effStatus);
    sensors[sensor] = {
      sensor,
      status: effStatus,
      stale: freshness.stale,
      observed_at: row.observed_at,
      retrieved_at: row.retrieved_at,
      expires_at: row.expires_at ?? null,
      age_seconds: freshness.age_seconds,
      max_age_seconds: maxAgeSeconds,
      values: row.values,
      units: row.units,
      quality: row.quality,
    };
  }

  let overallStatus = 'unavailable';
  if (statuses.length > 0) {
    if (statuses.every(s => s === 'fresh')) overallStatus = 'fresh';
    else if (statuses.every(s => s === 'stale' || s === 'unavailable')) overallStatus = 'stale';
    else overallStatus = 'partial';
  }

  return {
    version: 1,
    station,
    dataset: 'weather.observed-harbor',
    evaluated_at: nowIso,
    status: overallStatus,
    attribution: 'Town of Provincetown via Davis WeatherLink',
    sensors,
  };
}
