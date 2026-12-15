#!/usr/bin/env node
/**
 * One-shot CLI for WeatherLink archive backfill, hourly reconciliation, nightly gap audit,
 * and monthly export (#133). Exits cleanly after one execution for Railway cron scheduling.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { DavisWeatherLinkClient } from '../current/davis_client.mjs';
import { runHistoricBackfill } from './backfill.mjs';
import { ArchiveMemoryStore } from './memory_store.mjs';
import { auditArchiveGaps, reconcileRecentArchive } from './reconcile.mjs';
import { getMonthlyExport } from './handler.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = { mode: 'reconcile', fixture: false, station: 'harbor-weather', format: 'json', month: '2026-01' };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--fixture') out.fixture = true;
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
  const client = new DavisWeatherLinkClient();
  const store = new ArchiveMemoryStore({ mode: 'live' });
  if (args.mode === 'reconcile') {
    const res = await reconcileRecentArchive({ client, store, station: args.station, mode: 'live' });
    process.stdout.write(`${JSON.stringify(res, null, 2)}\n`);
    return;
  }
  throw new Error(`CLI mode ${args.mode} requires PostgreSQL binding (#135) or --fixture for offline verification`);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch(err => {
    process.stderr.write(`${err?.message || String(err)}\n`);
    process.exit(1);
  });
}
