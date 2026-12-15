/**
 * In-memory idempotent archive store (#133) extending #138 rules with:
 * - Composite identity key (station, sensor, source, kind, observed_at, interval_s)
 * - SHA-256 content hash excluding retrieval/retry timestamps
 * - Preserved first_retrieved_at and full revision history
 * - Station isolation and rejection of synthetic rows in live mode
 * - Checkpointing, backup export, and restore into an empty store
 */

import crypto from 'node:crypto';
import {
  checkFreshness,
  decodeCursor,
  encodeCursor,
  formatUtcIso,
  observationIdentityKey,
  parseUtcMs,
  validateObservation,
} from '../../observations/contract.mjs';

function sortKeysDeep(value) {
  if (Array.isArray(value)) {
    return value.map(sortKeysDeep);
  }
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => [k, sortKeysDeep(v)])
    );
  }
  return value;
}

export function contentDigest(row) {
  const canonical = sortKeysDeep({
    values: row.values || {},
    units: row.units || {},
    quality: row.quality ?? null,
    approval_status: row.approval_status ?? null,
    qualifier: row.qualifier ?? null,
    withdrawn: Boolean(row.withdrawn),
    vertical_reference: row.vertical_reference ?? null,
    mapping_version: row.mapping_version ?? null,
    window_start_at: row.window_start_at ?? null,
    window_end_at: row.window_end_at ?? null,
    permitted_fields: row.permitted_fields ?? null,
  });
  return crypto.createHash('sha256').update(JSON.stringify(canonical)).digest('hex');
}

function compareTuples(a, b) {
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] < b[i]) return -1;
    if (a[i] > b[i]) return 1;
  }
  return 0;
}

export class ArchiveMemoryStore {
  constructor({ mode = 'live' } = {}) {
    if (mode !== 'live' && mode !== 'test') {
      throw new Error(`Invalid ArchiveMemoryStore mode: ${mode}`);
    }
    this.mode = mode;
    this._accepted = new Map();
    this._revisions = new Map();
    this._checkpoints = new Map();
    this._coverageNotes = new Map();
  }

  putBatch(rows, { expectedUnits = null } = {}) {
    let inserted = 0;
    let revised = 0;
    let unchanged = 0;
    const ranges = new Map();

    // Validate full batch before mutating state (transactional all-or-nothing semantics)
    const prepared = [];
    for (const rawRow of rows) {
      const row = structuredClone(rawRow);
      validateObservation(row, { allowSynthetic: this.mode === 'test', expectedUnits });
      const key = observationIdentityKey(row);
      const digest = contentDigest(row);
      prepared.push({ key, row, digest });
    }

    for (const { key, row, digest } of prepared) {
      const existing = this._accepted.get(key);
      if (!existing) {
        row.first_retrieved_at = row.first_retrieved_at || row.retrieved_at;
        row.revision_num = 1;
        row.content_sha256 = digest;
        this._accepted.set(key, row);
        this._revisions.set(key, [structuredClone(row)]);
        inserted += 1;
      } else {
        const inRev = parseUtcMs(row.provider_revised_at || row.observed_at);
        const exRev = parseUtcMs(existing.provider_revised_at || existing.observed_at);
        if (digest === existing.content_sha256 || inRev < exRev) {
          unchanged += 1;
          continue;
        }
        row.first_retrieved_at = existing.first_retrieved_at || existing.retrieved_at;
        const history = this._revisions.get(key) || [existing];
        row.revision_num = history.length + 1;
        row.content_sha256 = digest;
        history.push(structuredClone(row));
        this._revisions.set(key, history);
        this._accepted.set(key, row);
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

    const stationNote = this._coverageNotes.get(station) || null;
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
        history_status: stationNote?.history_status ?? 'available',
      },
    };
  }

  revisionsFor(row) {
    return structuredClone(this._revisions.get(observationIdentityKey(row)) || []);
  }

  getCheckpoint(jobKey) {
    const cp = this._checkpoints.get(jobKey);
    return cp ? structuredClone(cp) : null;
  }

  setCheckpoint(jobKey, payload) {
    this._checkpoints.set(jobKey, structuredClone(payload));
  }

  setCoverageNote(station, note) {
    this._coverageNotes.set(station, structuredClone(note));
  }

  getCoverageNote(station) {
    const note = this._coverageNotes.get(station);
    return note ? structuredClone(note) : null;
  }

  count(station = null, kind = null) {
    let total = 0;
    for (const row of this._accepted.values()) {
      if (station && row.station !== station) continue;
      if (kind && row.kind !== kind) continue;
      total += 1;
    }
    return total;
  }

  earliestRecordAt(station, kind = 'archive') {
    let minMs = Infinity;
    let minIso = null;
    for (const row of this._accepted.values()) {
      if (row.station !== station || row.kind !== kind || row.withdrawn) continue;
      const obsMs = parseUtcMs(row.observed_at);
      if (obsMs < minMs) {
        minMs = obsMs;
        minIso = row.observed_at;
      }
    }
    return minIso;
  }

  exportBackup({ exportedAt } = {}) {
    const accepted = Array.from(this._accepted.values())
      .map(r => structuredClone(r))
      .sort((a, b) => observationIdentityKey(a).localeCompare(observationIdentityKey(b)));
    const revisions = {};
    for (const [k, list] of Array.from(this._revisions.entries()).sort(([a], [b]) =>
      a.localeCompare(b)
    )) {
      revisions[k] = structuredClone(list);
    }
    const checkpoints = Object.fromEntries(
      Array.from(this._checkpoints.entries()).sort(([a], [b]) => a.localeCompare(b))
    );
    const coverage_notes = Object.fromEntries(
      Array.from(this._coverageNotes.entries()).sort(([a], [b]) => a.localeCompare(b))
    );
    const body = {
      schema_version: 1,
      private_backup: true,
      exported_at: exportedAt || formatUtcIso(Date.now()),
      record_count: accepted.length,
      accepted,
      revisions,
      checkpoints,
      coverage_notes,
    };
    const sha256 = crypto
      .createHash('sha256')
      .update(JSON.stringify({ accepted, revisions, checkpoints, coverage_notes }))
      .digest('hex');
    return { ...body, payload_sha256: sha256 };
  }

  static restoreFromBackup(backup, { mode = 'live' } = {}) {
    if (!backup || backup.schema_version !== 1 || !Array.isArray(backup.accepted)) {
      throw new Error('Invalid archive backup payload');
    }
    const expectedDigest = crypto
      .createHash('sha256')
      .update(
        JSON.stringify({
          accepted: backup.accepted,
          revisions: backup.revisions || {},
          checkpoints: backup.checkpoints || {},
          coverage_notes: backup.coverage_notes || {},
        })
      )
      .digest('hex');
    if (backup.payload_sha256 && backup.payload_sha256 !== expectedDigest) {
      throw new Error('Backup checksum verification failed before restore');
    }

    const store = new ArchiveMemoryStore({ mode });
    // Reconstruct revision timeline in chronological order to guarantee full revision fidelity
    for (const list of Object.values(backup.revisions || {})) {
      store.putBatch(list);
    }
    // Also apply any accepted records not covered by revision map
    const remaining = [];
    for (const row of backup.accepted) {
      const k = observationIdentityKey(row);
      if (!store._accepted.has(k)) {
        remaining.push(row);
      }
    }
    if (remaining.length) {
      store.putBatch(remaining);
    }
    for (const [k, v] of Object.entries(backup.checkpoints || {})) {
      store.setCheckpoint(k, v);
    }
    for (const [k, v] of Object.entries(backup.coverage_notes || {})) {
      store.setCoverageNote(k, v);
    }
    return store;
  }
}
