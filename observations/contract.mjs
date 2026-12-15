/**
 * V4 environmental observation contract (ES module mirror of observations/contract.py).
 * Shared by WeatherLink (#131-#136) and contract conformance tests (#138).
 */

export const OBSERVATION_KINDS = Object.freeze([
  'current',
  'archive',
  'local',
  'derived_summary',
  'simulation',
]);

export const ALLOWED_SOURCES = Object.freeze(['usgs', 'weatherlink', 'synthetic']);

export const ALLOWED_QUALITY = Object.freeze([
  'ok',
  'provisional',
  'approved',
  'partial',
  'suspect',
  'missing',
  'withdrawn',
]);

export function parseUtcMs(value) {
  if (typeof value !== 'string' || !value.trim().endsWith('Z')) {
    throw new Error(`UTC timestamp must end with Z: ${String(value)}`);
  }
  const ms = Date.parse(value.trim());
  if (!Number.isFinite(ms)) {
    throw new Error(`Invalid UTC timestamp: ${String(value)}`);
  }
  return ms;
}

export function formatUtcIso(ms, { preserveMillis = false } = {}) {
  if (!Number.isFinite(ms)) {
    throw new Error(`Invalid epoch ms: ${String(ms)}`);
  }
  const iso = new Date(ms).toISOString();
  if (preserveMillis && !iso.endsWith('.000Z')) {
    return iso;
  }
  return iso.replace(/\.\d{3}Z$/, 'Z');
}

export function usgsInclusiveToHalfOpen(startIso, endIso) {
  const startMs = parseUtcMs(startIso);
  const endMs = parseUtcMs(endIso);
  if (endMs < startMs) {
    throw new Error('end must be >= start');
  }
  return [
    formatUtcIso(startMs - 1, { preserveMillis: true }),
    formatUtcIso(endMs, { preserveMillis: true }),
  ];
}

export function halfOpenToUsgsInclusive(startExclIso, endInclIso) {
  const startMs = parseUtcMs(startExclIso) + 1;
  const endMs = parseUtcMs(endInclIso);
  if (endMs < startMs) {
    throw new Error('endIncl must be >= startIncl');
  }
  return [
    formatUtcIso(startMs, { preserveMillis: true }),
    formatUtcIso(endMs, { preserveMillis: true }),
  ];
}

export function davisEpochToUtc(epochSeconds) {
  if (!Number.isInteger(epochSeconds) || epochSeconds < 0) {
    throw new Error(`Invalid Davis epoch seconds: ${String(epochSeconds)}`);
  }
  return formatUtcIso(epochSeconds * 1000);
}

export function utcToDavisEpoch(utcIso) {
  return Math.floor(parseUtcMs(utcIso) / 1000);
}

export function davisIntervalToWindow(observedAtIso, intervalS) {
  if (!Number.isInteger(intervalS) || intervalS <= 0) {
    throw new Error(`Archive interval_s must be positive integer, got ${String(intervalS)}`);
  }
  const endMs = parseUtcMs(observedAtIso);
  const startMs = endMs - intervalS * 1000;
  return [formatUtcIso(startMs), formatUtcIso(endMs)];
}

export function assertLiveSafe(row) {
  if (!row || typeof row !== 'object') {
    throw new Error('Missing observation row');
  }
  if (row.synthetic === true || row.kind === 'simulation' || row.source === 'synthetic') {
    throw new Error('Synthetic or simulated observation rejected from live endpoint');
  }
}

export function validateObservation(row, { allowSynthetic = true, expectedUnits = null } = {}) {
  if (!row || typeof row !== 'object' || Array.isArray(row)) {
    throw new Error('Observation must be an object');
  }
  const required = [
    'version',
    'station',
    'sensor',
    'source',
    'kind',
    'observed_at',
    'retrieved_at',
    'interval_s',
    'values',
    'quality',
    'synthetic',
  ];
  for (const field of required) {
    if (!(field in row)) {
      throw new Error(`Missing required observation field: ${field}`);
    }
  }
  if (row.version !== 1) throw new Error('observation.version must equal 1');
  if (!/^[a-z][a-z0-9-]*$/.test(String(row.station))) throw new Error('Invalid station key');
  if (!/^[a-z][a-z0-9_-]*$/.test(String(row.sensor))) throw new Error('Invalid sensor key');
  if (!ALLOWED_SOURCES.includes(row.source)) throw new Error(`Invalid source: ${row.source}`);
  if (!OBSERVATION_KINDS.includes(row.kind)) throw new Error(`Invalid kind: ${row.kind}`);
  if (!ALLOWED_QUALITY.includes(row.quality)) throw new Error(`Invalid quality: ${row.quality}`);
  if (!Number.isInteger(row.interval_s) || row.interval_s < 0) {
    throw new Error('interval_s must be integer >= 0');
  }
  if (typeof row.synthetic !== 'boolean') throw new Error('synthetic must be boolean');
  if (row.kind === 'simulation' && row.synthetic !== true) {
    throw new Error('simulation observation must have synthetic=true');
  }
  parseUtcMs(row.observed_at);
  parseUtcMs(row.retrieved_at);
  if (row.provider_revised_at != null) parseUtcMs(row.provider_revised_at);
  if (row.expires_at != null) parseUtcMs(row.expires_at);
  if (row.window_start_at != null && row.window_end_at != null) {
    if (parseUtcMs(row.window_end_at) < parseUtcMs(row.window_start_at)) {
      throw new Error('observation window_end_at must be >= window_start_at');
    }
  }
  if (!row.values || typeof row.values !== 'object' || Array.isArray(row.values)) {
    throw new Error('values must be an object');
  }
  for (const [k, v] of Object.entries(row.values)) {
    if (v !== null && typeof v !== 'number' && typeof v !== 'string' && typeof v !== 'boolean') {
      throw new Error(`Nested value rejected in values.${k}`);
    }
  }
  if (!allowSynthetic) {
    assertLiveSafe(row);
  }
  if (expectedUnits && row.units) {
    for (const [field, unit] of Object.entries(expectedUnits)) {
      if (field in row.units && row.units[field] !== unit) {
        throw new Error(`Unit mismatch for ${field}: expected ${unit}, got ${row.units[field]}`);
      }
    }
  }
}

export function filterPermittedFields(row, allowedFields = null) {
  const allow = new Set(allowedFields ?? row.permitted_fields ?? []);
  const copy = structuredClone(row);
  if (allow.size === 0) return copy;
  copy.values = Object.fromEntries(
    Object.entries(row.values || {}).filter(([k]) => allow.has(k))
  );
  if (copy.units && typeof copy.units === 'object') {
    copy.units = Object.fromEntries(
      Object.entries(copy.units).filter(([k]) => allow.has(k))
    );
  }
  copy.permitted_fields = Array.from(allow).sort();
  return copy;
}

export function observationIdentityKey(row) {
  const obsNorm = formatUtcIso(parseUtcMs(row.observed_at), { preserveMillis: true });
  return `${row.station}|${row.sensor}|${row.source}|${row.kind}|${obsNorm}|${Number(row.interval_s)}`;
}

function canonicalContent(row) {
  const sortObj = obj =>
    Object.fromEntries(Object.entries(obj || {}).sort(([a], [b]) => a.localeCompare(b)));
  return JSON.stringify({
    values: sortObj(row.values),
    units: sortObj(row.units),
    quality: row.quality ?? null,
    approval_status: row.approval_status ?? null,
    qualifier: row.qualifier ?? null,
    withdrawn: Boolean(row.withdrawn),
    vertical_reference: row.vertical_reference ? sortObj(row.vertical_reference) : null,
    mapping_version: row.mapping_version ?? null,
  });
}

export function encodeCursor(observedAt, sensor, kind, intervalS) {
  const payload = JSON.stringify({
    interval_s: Number(intervalS),
    kind: String(kind),
    observed_at: formatUtcIso(parseUtcMs(observedAt), { preserveMillis: true }),
    sensor: String(sensor),
    v: 1,
  });
  return Buffer.from(payload, 'utf8').toString('base64url');
}

export function decodeCursor(cursor) {
  if (typeof cursor !== 'string' || !cursor) {
    throw new Error('Empty cursor');
  }
  let data;
  try {
    data = JSON.parse(Buffer.from(cursor, 'base64url').toString('utf8'));
  } catch {
    throw new Error('Malformed cursor');
  }
  if (!data || typeof data !== 'object' || data.v !== 1) {
    throw new Error('Unsupported cursor version');
  }
  return [
    formatUtcIso(parseUtcMs(data.observed_at), { preserveMillis: true }),
    String(data.sensor),
    String(data.kind),
    Number(data.interval_s),
  ];
}

export function checkFreshness(
  observedAt,
  { now = new Date(), expiresAt = null, maxAgeSeconds = null, maxFutureSkewSeconds = 300 } = {}
) {
  const nowMs = now instanceof Date ? now.getTime() : parseUtcMs(now);
  if (!observedAt) {
    return { status: 'missing', age_seconds: null, stale: true, clock_skew_rejected: false };
  }
  const obsMs = parseUtcMs(observedAt);
  const ageS = Math.floor((nowMs - obsMs) / 1000);
  if (ageS < -maxFutureSkewSeconds) {
    return { status: 'missing', age_seconds: ageS, stale: true, clock_skew_rejected: true };
  }
  const expMs = expiresAt ? parseUtcMs(expiresAt) : null;
  const stale = Boolean(
    (expMs !== null && nowMs > expMs) || (maxAgeSeconds !== null && ageS > maxAgeSeconds)
  );
  return {
    status: stale ? 'stale' : 'fresh',
    age_seconds: Math.max(0, ageS),
    stale,
    clock_skew_rejected: false,
  };
}

function compareTuples(a, b) {
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return 0;
}

export class MemoryObservationStore {
  constructor({ mode = 'live' } = {}) {
    if (mode !== 'live' && mode !== 'test') {
      throw new Error(`Invalid store mode: ${mode}`);
    }
    this.mode = mode;
    this._accepted = new Map();
    this._revisions = new Map();
  }

  putBatch(rows, { expectedUnits = null } = {}) {
    let inserted = 0;
    let revised = 0;
    let unchanged = 0;
    const ranges = new Map();

    for (const rawRow of rows) {
      const row = structuredClone(rawRow);
      validateObservation(row, { allowSynthetic: this.mode === 'test', expectedUnits });
      const key = observationIdentityKey(row);
      const existing = this._accepted.get(key);
      if (!existing) {
        this._accepted.set(key, row);
        this._revisions.set(key, [row]);
        inserted += 1;
      } else {
        const inRev = parseUtcMs(row.provider_revised_at || row.observed_at);
        const exRev = parseUtcMs(existing.provider_revised_at || existing.observed_at);
        if (canonicalContent(row) === canonicalContent(existing) || inRev < exRev) {
          unchanged += 1;
          continue;
        }
        this._accepted.set(key, row);
        this._revisions.get(key).push(row);
        revised += 1;
      }

      const obsMs = parseUtcMs(row.observed_at);
      const prev = ranges.get(row.station);
      if (!prev) {
        ranges.set(row.station, [obsMs, obsMs]);
      } else {
        prev[0] = Math.min(prev[0], obsMs);
        prev[1] = Math.max(prev[1], obsMs);
      }
    }

    const affected_ranges = Array.from(ranges.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([station, [minMs, maxMs]]) => ({
        station,
        min_observed_at: formatUtcIso(minMs, { preserveMillis: true }),
        max_observed_at: formatUtcIso(maxMs, { preserveMillis: true }),
      }));

    return { inserted, revised, unchanged, affected_ranges };
  }

  latest(station, kind = 'current', { now = new Date(), maxAgeSeconds = null } = {}) {
    const bySensor = new Map();
    for (const row of this._accepted.values()) {
      if (row.station !== station || row.kind !== kind || row.withdrawn) continue;
      const prev = bySensor.get(row.sensor);
      if (!prev || parseUtcMs(row.observed_at) > parseUtcMs(prev.observed_at)) {
        bySensor.set(row.sensor, row);
      }
    }
    const result = {};
    for (const sensor of Array.from(bySensor.keys()).sort()) {
      const row = bySensor.get(sensor);
      result[sensor] = {
        observation: structuredClone(row),
        freshness: checkFreshness(row.observed_at, {
          now,
          expiresAt: row.expires_at ?? null,
          maxAgeSeconds,
        }),
        revisions: (this._revisions.get(observationIdentityKey(row)) || []).length,
      };
    }
    return result;
  }

  range({
    station,
    start,
    end,
    kind = null,
    cursor = null,
    limit = 500,
    includeWithdrawn = false,
    expectedStepSeconds = null,
  }) {
    if (!Number.isInteger(limit) || limit < 1 || limit > 5000) {
      throw new Error('limit must be between 1 and 5000');
    }
    const startMs = parseUtcMs(start);
    const endMs = parseUtcMs(end);
    if (endMs < startMs) throw new Error('end must be >= start');

    const cursorTuple = cursor ? decodeCursor(cursor) : null;
    const matching = [];
    for (const row of this._accepted.values()) {
      if (row.station !== station) continue;
      if (kind !== null && row.kind !== kind) continue;
      if (!includeWithdrawn && row.withdrawn) continue;
      const obsMs = parseUtcMs(row.observed_at);
      if (!(startMs < obsMs && obsMs <= endMs)) continue;
      matching.push(row);
    }

    const rowKey = r => [
      formatUtcIso(parseUtcMs(r.observed_at), { preserveMillis: true }),
      r.sensor,
      r.kind,
      Number(r.interval_s),
    ];
    matching.sort((a, b) => compareTuples(rowKey(a), rowKey(b)));

    const filtered = cursorTuple
      ? matching.filter(r => compareTuples(rowKey(r), cursorTuple) > 0)
      : matching;
    const page = filtered.slice(0, limit).map(r => structuredClone(r));
    const next_cursor =
      filtered.length > limit
        ? encodeCursor(
            page[page.length - 1].observed_at,
            page[page.length - 1].sensor,
            page[page.length - 1].kind,
            Number(page[page.length - 1].interval_s)
          )
        : null;

    const distinctMs = Array.from(new Set(matching.map(r => parseUtcMs(r.observed_at)))).sort(
      (a, b) => a - b
    );
    const gaps = [];
    let expected_count = null;
    let completeness_ratio = null;
    if (expectedStepSeconds && expectedStepSeconds > 0) {
      const totalS = Math.floor((endMs - startMs) / 1000);
      expected_count = Math.max(0, Math.floor(totalS / expectedStepSeconds));
      completeness_ratio =
        expected_count > 0
          ? Number(Math.min(1, distinctMs.length / expected_count).toFixed(4))
          : distinctMs.length > 0
            ? 1
            : 0;
      for (let i = 1; i < distinctMs.length; i += 1) {
        const diffS = Math.floor((distinctMs[i] - distinctMs[i - 1]) / 1000);
        if (diffS > expectedStepSeconds) {
          const missing = Math.floor(diffS / expectedStepSeconds) - 1;
          if (missing >= 1) {
            gaps.push({
              start: formatUtcIso(distinctMs[i - 1]),
              end: formatUtcIso(distinctMs[i]),
              missing_intervals: missing,
              reason: 'missing_upstream_intervals',
            });
          }
        }
      }
    }

    return {
      rows: page,
      next_cursor,
      coverage: {
        expected_count,
        observed_count: distinctMs.length,
        completeness_ratio,
        earliest_at: distinctMs.length ? formatUtcIso(distinctMs[0]) : null,
        latest_at: distinctMs.length ? formatUtcIso(distinctMs[distinctMs.length - 1]) : null,
        gaps,
      },
    };
  }
}
