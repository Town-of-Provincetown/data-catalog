/**
 * Read-only WeatherLink archive and export handlers (#133).
 * Enforces (start, end] UTC bounds, pagination, public field allowlists, and zero upstream Davis calls.
 */

import { projectByAccessTier } from '../contract/contract.mjs';
import { buildExportManifest, generateMonthlyExport } from './exports.mjs';
import { normalizeRangeParams, validateStoreAdapter } from './store_interface.mjs';

export async function getHistoryRange({
  store,
  station = 'harbor-weather',
  start,
  end,
  kind = 'archive',
  cursor = null,
  limit = 500,
  expectedStepSeconds = 300,
} = {}) {
  validateStoreAdapter(store);
  const q = normalizeRangeParams({
    station,
    start,
    end,
    kind,
    cursor,
    limit,
    expectedStepSeconds,
  });
  const res = await store.range(q);
  const publicRows = res.rows.map(r => projectByAccessTier(r, 'public'));
  return {
    version: 1,
    dataset: 'weather.history-harbor',
    edition: '2026-12-15.1',
    station,
    attribution: 'Town of Provincetown via Davis WeatherLink',
    window: { start: q.start, end: q.end, bound_type: '(start, end]' },
    rows: publicRows,
    next_cursor: res.next_cursor,
    coverage: res.coverage,
  };
}

export async function getMonthlyExport({
  store,
  station = 'harbor-weather',
  yearMonth,
  format = 'json',
  expectedStepSeconds = 300,
} = {}) {
  validateStoreAdapter(store);
  const exported = await generateMonthlyExport({
    store,
    station,
    yearMonth,
    format,
    expectedStepSeconds,
  });
  const manifest = buildExportManifest({ exportsList: [exported], station });
  return { exported, manifest };
}
