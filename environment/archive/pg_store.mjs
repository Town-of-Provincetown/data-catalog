/**
 * PostgreSQL adapter for WeatherLink archive operations (#133), aligned with #143 schema:
 * - obs_series, obs_revisions, obs_checkpoints
 * - Accepts an injected DB runner exposing async withTransaction(fn) and async query(sql, params)
 */

import {
  checkFreshness,
  decodeCursor,
  encodeCursor,
  formatUtcIso,
  parseUtcMs,
  validateObservation,
} from '../../observations/contract.mjs';
import { contentDigest } from './memory_store.mjs';

export class WeatherLinkPgStore {
  constructor({ db, mode = 'live' } = {}) {
    if (!db || typeof db.query !== 'function' || typeof db.withTransaction !== 'function') {
      throw new Error('WeatherLinkPgStore requires db with query() and withTransaction()');
    }
    this.db = db;
    this.mode = mode;
  }

  async putBatch(rows, { expectedUnits = null } = {}) {
    const prepared = rows.map(raw => {
      const row = structuredClone(raw);
      validateObservation(row, { allowSynthetic: this.mode === 'test', expectedUnits });
      return { row, digest: contentDigest(row) };
    });

    return this.db.withTransaction(async tx => {
      let inserted = 0;
      let revised = 0;
      let unchanged = 0;
      const ranges = new Map();

      for (const { row, digest } of prepared) {
        const seriesRes = await tx.query(
          `INSERT INTO obs_series (station, sensor, source, dataset, edition, access_tier, synthetic)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (station, sensor, source)
           DO UPDATE SET dataset = EXCLUDED.dataset, edition = EXCLUDED.edition
           RETURNING series_id`,
          [
            row.station,
            row.sensor,
            row.source,
            row.dataset || 'weather.history-harbor',
            row.edition || '2026-12-15.1',
            'public',
            Boolean(row.synthetic),
          ]
        );
        const seriesId = seriesRes.rows[0].series_id;

        const existingRes = await tx.query(
          `SELECT revision_num, content_hash, provider_revised_at, first_retrieved_at
           FROM obs_revisions
           WHERE series_id = $1 AND kind = $2 AND observed_at = $3 AND interval_s = $4 AND is_accepted = TRUE
           LIMIT 1`,
          [seriesId, row.kind, row.observed_at, row.interval_s]
        );

        const revAt = row.provider_revised_at || row.observed_at;
        if (existingRes.rows.length === 0) {
          await tx.query(
            `INSERT INTO obs_revisions (
               series_id, kind, observed_at, interval_s, window_start_at, window_end_at,
               revision_num, content_hash, provider_revised_at, first_retrieved_at, last_retrieved_at,
               expires_at, values_json, units_json, quality, permitted_fields, mapping_version,
               attribution, is_withdrawn, is_accepted
             ) VALUES (
               $1, $2, $3, $4, $5, $6,
               1, $7, $8, $9, $9,
               $10, $11::jsonb, $12::jsonb, $13, $14::jsonb, $15,
               $16, $17, TRUE
             )`,
            [
              seriesId,
              row.kind,
              row.observed_at,
              row.interval_s,
              row.window_start_at ?? null,
              row.window_end_at ?? null,
              digest,
              revAt,
              row.retrieved_at,
              row.expires_at ?? null,
              JSON.stringify(row.values),
              JSON.stringify(row.units || {}),
              row.quality,
              JSON.stringify(row.permitted_fields || []),
              row.mapping_version || 'weatherlink-2026-12-15.1',
              row.attribution || 'Town of Provincetown via Davis WeatherLink',
              Boolean(row.withdrawn),
            ]
          );
          inserted += 1;
        } else {
          const prev = existingRes.rows[0];
          const inRevMs = parseUtcMs(revAt);
          const prevRevMs = parseUtcMs(prev.provider_revised_at);
          if (prev.content_hash === digest || inRevMs < prevRevMs) {
            unchanged += 1;
            continue;
          }
          const nextNum = Number(prev.revision_num) + 1;
          await tx.query(
            `UPDATE obs_revisions
             SET is_accepted = FALSE
             WHERE series_id = $1 AND kind = $2 AND observed_at = $3 AND interval_s = $4 AND is_accepted = TRUE`,
            [seriesId, row.kind, row.observed_at, row.interval_s]
          );
          await tx.query(
            `INSERT INTO obs_revisions (
               series_id, kind, observed_at, interval_s, window_start_at, window_end_at,
               revision_num, content_hash, provider_revised_at, first_retrieved_at, last_retrieved_at,
               expires_at, values_json, units_json, quality, permitted_fields, mapping_version,
               attribution, is_withdrawn, is_accepted
             ) VALUES (
               $1, $2, $3, $4, $5, $6,
               $7, $8, $9, $10, $11,
               $12, $13::jsonb, $14::jsonb, $15, $16::jsonb, $17,
               $18, $19, TRUE
             )`,
            [
              seriesId,
              row.kind,
              row.observed_at,
              row.interval_s,
              row.window_start_at ?? null,
              row.window_end_at ?? null,
              nextNum,
              digest,
              revAt,
              prev.first_retrieved_at,
              row.retrieved_at,
              row.expires_at ?? null,
              JSON.stringify(row.values),
              JSON.stringify(row.units || {}),
              row.quality,
              JSON.stringify(row.permitted_fields || []),
              row.mapping_version || 'weatherlink-2026-12-15.1',
              row.attribution || 'Town of Provincetown via Davis WeatherLink',
              Boolean(row.withdrawn),
            ]
          );
          revised += 1;
        }

        const obsMs = parseUtcMs(row.observed_at);
        const r = ranges.get(row.station);
        if (!r) ranges.set(row.station, [obsMs, obsMs]);
        else {
          r[0] = Math.min(r[0], obsMs);
          r[1] = Math.max(r[1], obsMs);
        }
      }

      return {
        inserted,
        revised,
        unchanged,
        affected_ranges: Array.from(ranges.entries())
          .sort(([a], [b]) => a.localeCompare(b))
          .map(([station, [minMs, maxMs]]) => ({
            station,
            min_observed_at: formatUtcIso(minMs, { preserveMillis: true }),
            max_observed_at: formatUtcIso(maxMs, { preserveMillis: true }),
          })),
      };
    });
  }

  async latest(station, kind = 'current', { now = new Date(), maxAgeSeconds = null } = {}) {
    const res = await this.db.query(
      `SELECT DISTINCT ON (s.sensor)
         s.station, s.sensor, s.source, s.dataset, s.edition, s.synthetic,
         r.kind, r.observed_at, r.interval_s, r.window_start_at, r.window_end_at,
         r.revision_num, r.provider_revised_at, r.first_retrieved_at, r.last_retrieved_at,
         r.expires_at, r.values_json, r.units_json, r.quality, r.permitted_fields,
         r.mapping_version, r.attribution, r.is_withdrawn
       FROM obs_revisions r
       JOIN obs_series s ON s.series_id = r.series_id
       WHERE s.station = $1 AND r.kind = $2 AND r.is_accepted = TRUE AND r.is_withdrawn = FALSE
       ORDER BY s.sensor ASC, r.observed_at DESC`,
      [station, kind]
    );
    const out = {};
    for (const row of res.rows) {
      const obs = _dbRowToObservation(row);
      out[row.sensor] = {
        observation: obs,
        freshness: checkFreshness(obs.observed_at, {
          now,
          expiresAt: obs.expires_at,
          maxAgeSeconds,
        }),
        revisions: Number(row.revision_num || 1),
      };
    }
    return out;
  }

  async range({
    station,
    start,
    end,
    kind = null,
    cursor = null,
    limit = 500,
    includeWithdrawn = false,
  }) {
    if (!Number.isInteger(limit) || limit < 1 || limit > 5000) {
      throw new Error('limit must be between 1 and 5000');
    }
    const cursorTuple = cursor ? decodeCursor(cursor) : null;
    const params = [station, start, end];
    const clauses = ['s.station = $1', 'r.observed_at > $2', 'r.observed_at <= $3', 'r.is_accepted = TRUE'];
    if (!includeWithdrawn) {
      clauses.push('r.is_withdrawn = FALSE');
    }
    if (kind !== null) {
      params.push(kind);
      clauses.push(`r.kind = $${params.length}`);
    }
    if (cursorTuple) {
      params.push(cursorTuple[0], cursorTuple[1], cursorTuple[2], cursorTuple[3]);
      const i = params.length - 3;
      clauses.push(
        `(r.observed_at, s.sensor, r.kind, r.interval_s) > ($${i}, $${i + 1}, $${i + 2}, $${i + 3})`
      );
    }
    params.push(limit + 1);
    const sql = `
      SELECT s.station, s.sensor, s.source, s.dataset, s.edition, s.synthetic,
             r.kind, r.observed_at, r.interval_s, r.window_start_at, r.window_end_at,
             r.revision_num, r.provider_revised_at, r.first_retrieved_at, r.last_retrieved_at,
             r.expires_at, r.values_json, r.units_json, r.quality, r.permitted_fields,
             r.mapping_version, r.attribution, r.is_withdrawn
      FROM obs_revisions r
      JOIN obs_series s ON s.series_id = r.series_id
      WHERE ${clauses.join(' AND ')}
      ORDER BY r.observed_at ASC, s.sensor ASC, r.kind ASC, r.interval_s ASC
      LIMIT $${params.length}
    `;
    const res = await this.db.query(sql, params);
    const hasMore = res.rows.length > limit;
    const rows = res.rows.slice(0, limit).map(_dbRowToObservation);
    const next_cursor = hasMore
      ? encodeCursor(
          rows[rows.length - 1].observed_at,
          rows[rows.length - 1].sensor,
          rows[rows.length - 1].kind,
          Number(rows[rows.length - 1].interval_s)
        )
      : null;

    return {
      rows,
      next_cursor,
      coverage: {
        expected_count: null,
        observed_count: rows.length,
        completeness_ratio: null,
        earliest_at: rows.length ? rows[0].observed_at : null,
        latest_at: rows.length ? rows[rows.length - 1].observed_at : null,
        gaps: [],
        history_status: 'available',
      },
    };
  }

  async recordHealthEvent(event) {
    if (this.mode === 'live' && event.synthetic) {
      throw new Error('Synthetic health event rejected in live mode');
    }
    await this.db.query(
      `INSERT INTO obs_health_events (feed_id, station, source, status, synthetic, payload_json)
       VALUES ($1, $2, 'weatherlink', $3, $4, $5::jsonb)`,
      [event.feed_id, event.station, event.status, Boolean(event.synthetic), JSON.stringify(event)]
    );
  }

  async latestHealthEvent(feedId) {
    const res = await this.db.query(
      `SELECT payload_json FROM obs_health_events
       WHERE feed_id = $1 ORDER BY recorded_at DESC, event_id DESC LIMIT 1`,
      [feedId]
    );
    return res.rows[0]?.payload_json ?? null;
  }

  async getCheckpoint(jobKey) {
    const res = await this.db.query(
      'SELECT checkpoint_json FROM obs_checkpoints WHERE job_key = $1',
      [jobKey]
    );
    return res.rows[0]?.checkpoint_json ?? null;
  }

  async setCheckpoint(jobKey, payload) {
    await this.db.query(
      `INSERT INTO obs_checkpoints (job_key, checkpoint_json, updated_at)
       VALUES ($1, $2::jsonb, NOW())
       ON CONFLICT (job_key) DO UPDATE SET checkpoint_json = EXCLUDED.checkpoint_json, updated_at = NOW()`,
      [jobKey, JSON.stringify(payload)]
    );
  }
}

function _dbRowToObservation(r) {
  return {
    version: 1,
    dataset: r.dataset,
    edition: r.edition,
    station: r.station,
    sensor: r.sensor,
    source: r.source,
    kind: r.kind,
    observed_at: r.observed_at,
    window_start_at: r.window_start_at ?? null,
    window_end_at: r.window_end_at ?? null,
    interval_s: Number(r.interval_s),
    retrieved_at: r.last_retrieved_at,
    first_retrieved_at: r.first_retrieved_at,
    provider_revised_at: r.provider_revised_at ?? null,
    expires_at: r.expires_at ?? null,
    values: r.values_json,
    units: r.units_json,
    vertical_reference: null,
    quality: r.quality,
    permitted_fields: r.permitted_fields,
    attribution: r.attribution,
    mapping_version: r.mapping_version,
    withdrawn: Boolean(r.is_withdrawn),
    synthetic: Boolean(r.synthetic),
    revision_num: Number(r.revision_num || 1),
  };
}
