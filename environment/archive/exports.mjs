/**
 * Monthly CSV/JSON public exporters and SHA-256 manifest builder for WeatherLink archive (#133).
 * Enforces strict #131 public field allowlists on every emitted file and keeps backups private.
 */

import crypto from 'node:crypto';
import { formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';
import { FIELD_DICTIONARY, projectByAccessTier } from '../contract/contract.mjs';

const ATTRIBUTION = 'Town of Provincetown via Davis WeatherLink';

export function monthBoundsUtc(yearMonth) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(yearMonth || ''));
  if (!m) {
    throw new Error(`Invalid yearMonth ${String(yearMonth)}; expected YYYY-MM`);
  }
  const year = Number(m[1]);
  const month = Number(m[2]);
  if (month < 1 || month > 12) {
    throw new Error(`Invalid month in ${yearMonth}`);
  }
  const endMs = Date.UTC(year, month, 0, 23, 59, 59); // end of last UTC day in month (inclusive)
  // Inclusive month: (prev month last second, end of last day of month]
  const startMs = Date.UTC(year, month - 1, 1, 0, 0, 0) - 1000;
  return {
    start_excl: formatUtcIso(startMs),
    end_incl: formatUtcIso(endMs),
    display_start: formatUtcIso(Date.UTC(year, month - 1, 1, 0, 0, 0)),
    display_end: formatUtcIso(endMs),
  };
}

function csvEscape(val) {
  if (val === null || val === undefined) return '';
  const s = String(val);
  if (/[",\n\r]/.test(s)) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export async function generateMonthlyExport({
  store,
  station = 'harbor-weather',
  yearMonth,
  format = 'json',
  expectedStepSeconds = 300,
  exportedAt = null,
} = {}) {
  if (format !== 'json' && format !== 'csv') {
    throw new Error(`Unsupported export format: ${format}`);
  }
  const bounds = monthBoundsUtc(yearMonth);
  const allRows = [];
  let cursor = null;
  let lastCoverage = null;

  do {
    const page = await store.range({
      station,
      start: bounds.start_excl,
      end: bounds.end_incl,
      kind: 'archive',
      cursor,
      limit: 5000,
      expectedStepSeconds,
    });
    for (const r of page.rows) {
      allRows.push(projectByAccessTier(r, 'public'));
    }
    lastCoverage = page.coverage;
    cursor = page.next_cursor;
  } while (cursor);

  // Build ordered field list present in public archive schema
  const publicArchiveFields = Object.entries(FIELD_DICTIONARY.fields)
    .filter(([, spec]) => spec.access_tier === 'public' && spec.kind_applicability.includes('archive'))
    .map(([name]) => name);
  const units = Object.fromEntries(
    publicArchiveFields.map(f => [f, FIELD_DICTIONARY.fields[f].canonical_unit])
  );
  const generatedAtIso = exportedAt || formatUtcIso(Date.now());
  const maxRevision = allRows.reduce((acc, r) => Math.max(acc, Number(r.revision_num || 1)), 0);

  let content;
  let mimeType;
  if (format === 'json') {
    const payload = {
      schema_version: 1,
      dataset: 'weather.history-harbor',
      edition: '2026-12-15.1',
      station,
      month: yearMonth,
      window: { start: bounds.display_start, end: bounds.display_end, bound_type: '(start_excl, end_incl]' },
      attribution: ATTRIBUTION,
      generated_at: generatedAtIso,
      max_revision: maxRevision,
      units,
      coverage: lastCoverage,
      rows: allRows.map(r => ({
        observed_at: r.observed_at,
        window_start_at: r.window_start_at,
        window_end_at: r.window_end_at,
        interval_s: r.interval_s,
        sensor: r.sensor,
        quality: r.quality,
        revision_num: r.revision_num || 1,
        provider_revised_at: r.provider_revised_at,
        values: r.values,
      })),
    };
    content = `${JSON.stringify(payload, null, 2)}\n`;
    mimeType = 'application/json';
  } else {
    const header = [
      'observed_at',
      'window_start_at',
      'window_end_at',
      'interval_s',
      'sensor',
      'quality',
      'revision_num',
      'attribution',
      ...publicArchiveFields,
    ];
    const lines = [
      `# dataset=weather.history-harbor month=${yearMonth} attribution="${ATTRIBUTION}" coverage_observed=${lastCoverage?.observed_count ?? 0}`,
      header.join(','),
    ];
    for (const r of allRows) {
      lines.push(
        [
          r.observed_at,
          r.window_start_at || '',
          r.window_end_at || '',
          r.interval_s,
          r.sensor,
          r.quality,
          r.revision_num || 1,
          ATTRIBUTION,
          ...publicArchiveFields.map(f => r.values?.[f] ?? ''),
        ]
          .map(csvEscape)
          .join(',')
      );
    }
    content = `${lines.join('\n')}\n`;
    mimeType = 'text/csv';
  }

  const sha256 = crypto.createHash('sha256').update(content, 'utf8').digest('hex');
  return {
    filename: `weather-history-${station}-${yearMonth}.${format}`,
    format,
    mime_type: mimeType,
    sha256,
    byte_length: Buffer.byteLength(content, 'utf8'),
    record_count: allRows.length,
    coverage: lastCoverage,
    attribution: ATTRIBUTION,
    units,
    max_revision: maxRevision,
    content,
  };
}

export function buildExportManifest({ exportsList, station = 'harbor-weather', generatedAt = null } = {}) {
  const genIso = generatedAt || formatUtcIso(Date.now());
  return {
    schema_version: 1,
    dataset: 'weather.history-harbor',
    edition: '2026-12-15.1',
    station,
    attribution: ATTRIBUTION,
    generated_at: genIso,
    files: exportsList.map(exp => ({
      filename: exp.filename,
      format: exp.format,
      sha256: exp.sha256,
      byte_length: exp.byte_length,
      record_count: exp.record_count,
      max_revision: exp.max_revision,
      coverage: exp.coverage,
    })),
  };
}
