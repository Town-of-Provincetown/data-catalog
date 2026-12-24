#!/usr/bin/env node
/**
 * One-shot CLI for WeatherLink archive backfill, hourly reconciliation, nightly gap audit,
 * and monthly export (#133). Exits cleanly after one execution for Railway cron scheduling.
 * Live reconcile first resumes the checkpointed backfill, so a first run loads all history and a
 * later run fills any period the worker missed.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { formatUtcIso } from '../../observations/contract.mjs';
import { DavisWeatherLinkClient, scrubSensitiveText } from '../current/davis_client.mjs';
import { runHistoricBackfill } from './backfill.mjs';
import { ArchiveMemoryStore } from './memory_store.mjs';
import { auditArchiveGaps, reconcileRecentArchive } from './reconcile.mjs';
import { getMonthlyExport } from './handler.mjs';
import { openWeatherLinkStore } from './pg_db.mjs';

// First day with station records; earlier days return no data from WeatherLink.
const HISTORY_START = '2026-06-07T00:00:00Z';
const ARCHIVE_STEP_SECONDS = 900;

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = { mode: 'reconcile', fixture: false, station: 'harbor-weather', format: 'json', month: '2026-01' };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--fixture') out.fixture = true;
    else if (a === '--reconcile') out.mode = 'reconcile';
    else if (a === '--backfill') out.mode = 'backfill';
    else if (a.startsWith('--mode=')) out.mode = a.slice(7);
    else if (a === '--mode' && argv[i + 1]) out.mode = argv[++i];
    else if (a.startsWith('--station=')) out.station = a.slice(10);
    else if (a.startsWith('--month=')) out.month = a.slice(8);
    else if (a.startsWith('--format=')) out.format = a.slice(9);
  }
  return out;
}

async function runFixtureCli(args) {
  const fixturePath = path.join(__dirname, 'fixtures', 'correction_fixture.json');
  const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));
  const store = new ArchiveMemoryStore({ mode: 'test' });
  store.putBatch(fixture.initial_rows);

  const client = {
    async getHistoric() {
      return fixture.davis_correction_payload;
    },
  };

  if (args.mode === 'backfill') {
    return runHistoricBackfill({
      client,
      store,
      station: args.station,
      startIso: '2026-01-15T00:00:00Z',
      endIso: '2026-01-16T00:00:00Z',
      mode: 'test',
      now: new Date('2026-01-16T01:00:00Z'),
    });
  }
  if (args.mode === 'gap-audit') {
    return auditArchiveGaps({
      store,
      station: args.station,
      startIso: '2026-01-15T00:00:00Z',
      endIso: '2026-01-16T00:00:00Z',
      now: new Date('2026-01-16T01:00:00Z'),
    });
  }
  if (args.mode === 'export') {
    const { exported, manifest } = await getMonthlyExport({
      store,
      station: args.station,
      yearMonth: args.month,
      format: args.format,
    });
    return { filename: exported.filename, sha256: exported.sha256, manifest };
  }
  return reconcileRecentArchive({
    client,
    store,
    station: args.station,
    now: new Date('2026-01-15T06:00:00Z'),
    mode: 'test',
  });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.fixture) {
    const out = await runFixtureCli(args);
    process.stdout.write(`${JSON.stringify(out, null, 2)}\n`);
    return;
  }
  if (args.mode !== 'reconcile' && args.mode !== 'backfill') {
    throw new Error(`CLI mode ${args.mode} supports --fixture only`);
  }
  const { store, close } = await openWeatherLinkStore();
  try {
    const res = await runLiveArchive({
      client: new DavisWeatherLinkClient(),
      store,
      station: args.station,
      reconcile: args.mode === 'reconcile',
    });
    process.stdout.write(`${scrubSensitiveText(JSON.stringify(res))}\n`);
    if (!res.ok) process.exitCode = 1;
  } finally {
    await close();
  }
}

export async function runLiveArchive({ client, store, station = 'harbor-weather', reconcile = true, now = new Date() }) {
  const checkpoint = await store.getCheckpoint(`weatherlink-backfill-${station}`);
  const backfill = await runHistoricBackfill({
    client,
    store,
    station,
    startIso: checkpoint?.last_completed_end ?? HISTORY_START,
    endIso: formatUtcIso(now.getTime()),
    expectedStepSeconds: ARCHIVE_STEP_SECONDS,
    now,
  });
  if (!backfill.ok || !reconcile) return { ok: backfill.ok, backfill };
  // Overlap the last hours again to pick up late uploads and corrections.
  return { ok: true, backfill, reconcile: await reconcileRecentArchive({ client, store, station, now }) };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch(err => {
    process.stderr.write(`${scrubSensitiveText(err?.message || String(err))}\n`);
    process.exit(1);
  });
}
