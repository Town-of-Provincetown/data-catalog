/**
 * Cloud fallback (#132), dual-failure expiry, out-of-order guard, and archive/summary exclusion (#133/#134).
 */

import { parseUtcMs } from '../../observations/contract.mjs';

export function resolveWithCloudFallback({
  localRow = null,
  cloudRow = null,
  localEnabled = false,
  nowUtc,
  localMaxAgeS = 30,
  cloudMaxAgeS = 900,
  previousAcceptedAtUtc = null,
}) {
  const nowMs = parseUtcMs(nowUtc);
  const prevMs = previousAcceptedAtUtc ? parseUtcMs(previousAcceptedAtUtc) : null;

  const evalRow = (row, maxAgeS) => {
    if (!row) return null;
    const obsMs = parseUtcMs(row.observed_at);
    const expMs = row.expires_at ? parseUtcMs(row.expires_at) : obsMs + maxAgeS * 1000;
    const ageS = Math.max(0, Math.floor((nowMs - obsMs) / 1000));
    const stale = nowMs > expMs || ageS > maxAgeS;
    const outOfOrder = prevMs !== null && obsMs < prevMs;
    return { row, obsMs, ageS, stale, outOfOrder };
  };

  const localEval = localEnabled ? evalRow(localRow, localMaxAgeS) : null;
  if (localEval && !localEval.stale && !localEval.outOfOrder) {
    return {
      source_mode: 'local',
      status: 'fresh',
      age_seconds: localEval.ageS,
      observation: localEval.row,
    };
  }

  const cloudEval = evalRow(cloudRow, cloudMaxAgeS);
  if (cloudEval && !cloudEval.stale && !cloudEval.outOfOrder) {
    return {
      source_mode: 'cloud_fallback',
      status: 'fresh',
      age_seconds: cloudEval.ageS,
      observation: cloudEval.row,
    };
  }

  // Both failed/expired or recovery timestamp arrived out of order
  if ((localEval && localEval.outOfOrder) || (cloudEval && cloudEval.outOfOrder)) {
    return {
      source_mode: 'rejected_out_of_order',
      status: 'stale',
      age_seconds: null,
      observation: null,
    };
  }
  const bestExpired = cloudEval || localEval;
  return {
    source_mode: bestExpired ? 'expired' : 'unavailable',
    status: bestExpired ? 'stale' : 'missing',
    age_seconds: bestExpired ? bestExpired.ageS : null,
    observation: bestExpired ? bestExpired.row : null,
  };
}

/** Keep high-frequency kind='local' streams strictly out of #133 archive stats & #134 rainfall/wind totals. */
export function excludeLocalFromArchiveAndSummary(records) {
  return (records || []).filter((r) => r && r.kind !== 'local');
}
