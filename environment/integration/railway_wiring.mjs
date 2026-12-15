/**
 * Railway cron wiring & health lifecycle exercises for WeatherLink modules (#132, #133, #134, #145, #135).
 */

import { collectCurrentOnce } from '../current/collector.mjs';
import { ArchiveMemoryStore } from '../archive/memory_store.mjs';
import { runHistoricBackfill } from '../archive/backfill.mjs';
import { auditArchiveGaps, reconcileRecentArchive } from '../archive/reconcile.mjs';
import { recomputeAffectedPeriods } from '../summaries/aggregator.mjs';

export const WEATHERLINK_RAILWAY_JOBS = Object.freeze({
  'weatherlink-current': { cron_utc: '*/5 * * * *', cadence_seconds: 300, max_age_seconds: 900 },
  'weatherlink-archive': { cron_utc: '15 * * * *', cadence_seconds: 3600 },
  'weatherlink-backfill': { cron_utc: null, cadence_seconds: null },
  'summaries-nightly': { cron_utc: '30 5 * * *', cadence_seconds: 86400 },
});

export function buildWeatherLinkHealthEvent({ latestResult, nowIso, httpStatus = 200, error = null }) {
  const obsEntries = Object.values(latestResult?.sensors || {});
  const newestObs = obsEntries.map(s => s.observed_at).filter(Boolean).sort().slice(-1)[0] || null;
  const maxAge = Math.max(0, ...obsEntries.map(s => s.age_seconds ?? 0));
  const status = error ? 'provider_failure' : latestResult?.status || 'missing_data';
  return {
    version: 1,
    feed_id: 'weather.observed-harbor',
    dataset: 'weather.observed-harbor',
    station: latestResult?.station || 'harbor-weather',
    provider: 'Town of Provincetown via Davis WeatherLink',
    data_kind: 'observation',
    synthetic: false,
    status: status === 'unavailable' ? 'missing_data' : status,
    warning: status !== 'fresh',
    source_time: newestObs,
    retrieved_at: obsEntries[0]?.retrieved_at || null,
    last_attempt: nowIso,
    last_success: error ? null : nowIso,
    next_expected_update: new Date(Date.parse(nowIso) + 300_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    expires_at: obsEntries[0]?.expires_at || null,
    age_seconds: obsEntries.length ? maxAge : null,
    max_age_seconds: 900,
    http_status: httpStatus,
    retained_last_good: Boolean(error && newestObs),
    failure_reason: error ? String(error) : null,
    affected_consumers: ['weather'],
    checks: { upstream_ok: !error },
  };
}

export async function exerciseWeatherLinkLifecycle({
  router,
  station = 'harbor-weather',
  currentClient,
  archiveClient,
  recoveryCurrentClient = null,
  synthetic = true,
  backfillStartIso,
  backfillEndIso,
  nowIso,
  summaryDayEastern = null,
}) {
  const store = router.store;
  const mode = synthetic ? 'test' : 'live';
  const baseMs = Date.parse(nowIso);

  // 1. Scheduled current read
  const curRun = await collectCurrentOnce({
    client: currentClient,
    store,
    station,
    now: new Date(baseMs),
    mode,
  });

  // 2. Interrupted backfill + resume checkpoint
  const part = await runHistoricBackfill({
    client: archiveClient,
    store,
    station,
    startIso: backfillStartIso,
    endIso: backfillEndIso,
    stopAfterWindows: 1,
    mode,
    now: new Date(baseMs),
  });
  const cp = await store.getCheckpoint(`weatherlink-backfill-${station}`);
  const resumed = await runHistoricBackfill({
    client: archiveClient,
    store,
    station,
    startIso: cp?.next_resume_from || backfillStartIso,
    endIso: backfillEndIso,
    mode,
    now: new Date(baseMs),
  });

  // 3. Reconcile correction -> rebuild affected summaries & audit gaps
  const rec = await reconcileRecentArchive({
    client: archiveClient,
    store,
    station,
    now: new Date(backfillEndIso),
    overlapSeconds: 86400,
    mode,
  });
  const affectedRanges =
    rec.affected_ranges && rec.affected_ranges.length ? rec.affected_ranges : resumed.affected_ranges || [];
  const rebuilt = await recomputeAffectedPeriods({
    store,
    station,
    affectedRanges,
    synthetic,
  });
  const gapsAudit = await auditArchiveGaps({
    store,
    station,
    startIso: backfillStartIso,
    endIso: backfillEndIso,
    expectedStepSeconds: 300,
    now: new Date(baseMs),
  });

  // 4. Stale check + provider failure health + recovery + offline archive/summary/export + backup/restore
  const staleMs = baseMs + 20 * 60 * 1000;
  const staleIso = new Date(staleMs).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const staleCheck = await router.handle(`/v1/environment/stations/${station}/latest`, {
    now: new Date(staleMs),
  });
  const failHealth = buildWeatherLinkHealthEvent({
    latestResult: staleCheck.body,
    nowIso: staleIso,
    httpStatus: 503,
    error: 'Davis WeatherLink API unreachable (test)',
  });

  if (recoveryCurrentClient) {
    await collectCurrentOnce({
      client: recoveryCurrentClient,
      store,
      station,
      now: new Date(baseMs + 25 * 60 * 1000),
      mode,
    });
  }
  const recoveryCheck = await router.handle(`/v1/environment/stations/${station}/latest`, {
    now: new Date(baseMs + (recoveryCurrentClient ? 26 : 1) * 60 * 1000),
  });

  const offlineHistory = await router.handle(`/v1/environment/stations/${station}/history`, {
    query: { start: backfillStartIso, end: backfillEndIso, limit: '50' },
  });
  const offlineSummary = await router.handle(`/v1/environment/stations/${station}/summaries`, {
    query: { period_kind: 'daily', period: summaryDayEastern || backfillEndIso.slice(0, 10) },
  });
  const offlineExport = await router.handle(`/v1/environment/stations/${station}/exports`, {
    query: { month: backfillEndIso.slice(0, 7), format: 'csv' },
  });

  const backup = store.exportBackup({ exportedAt: nowIso });
  const restored = ArchiveMemoryStore.restoreFromBackup(backup, { mode });

  return {
    currentInserted: curRun.batch.inserted,
    partialBackfill: part,
    resumedBackfill: resumed,
    checkpointPresent: Boolean(cp),
    reconcile: rec,
    rebuiltSummariesCount: rebuilt.hourly.length + rebuilt.daily.length + rebuilt.monthly.length,
    rebuiltDailyCount: rebuilt.daily.length,
    gapsCount: (gapsAudit.missing_periods?.length || 0) + (gapsAudit.unrecoverable_gaps?.length || 0),
    staleStatus: staleCheck.body.status,
    failHealthStatus: failHealth.status,
    failRetainedLastGood: failHealth.retained_last_good,
    recoveryStatus: recoveryCheck.body.status,
    offlineHistoryCount: offlineHistory.body.rows.length,
    offlineSummaryCount: offlineSummary.body.summaries.length,
    offlineExportSha256: offlineExport.body.exported.sha256,
    backupRestoredCount: restored.count(station),
    storeCount: store.count(station),
  };
}
