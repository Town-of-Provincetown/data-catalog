#!/usr/bin/env node
/**
 * One-shot CLI to build/recompute WeatherLink summaries from stored archive history (#134).
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { ArchiveMemoryStore } from '../archive/memory_store.mjs';
import { recomputeAffectedPeriods } from './aggregator.mjs';
import { getWeatherSummaries } from './handler.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));

function parseArgs(argv) {
  const out = { fixture: false, station: 'harbor-weather', periodKind: 'daily', period: '2026-01-15' };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a === '--fixture') out.fixture = true;
    else if (a.startsWith('--station=')) out.station = a.slice(10);
    else if (a.startsWith('--period-kind=')) out.periodKind = a.slice(14);
    else if (a.startsWith('--period=')) out.period = a.slice(9);
  }
  return out;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.fixture) {
    throw new Error('Live summary rebuild requires PostgreSQL store binding (#135); pass --fixture for offline verification');
  }
  const fixturePath = path.join(__dirname, '..', 'archive', 'fixtures', 'correction_fixture.json');
  const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));
  const store = new ArchiveMemoryStore({ mode: 'test' });
  store.putBatch(fixture.initial_rows);
  const corrRes = store.putBatch(fixture.correction_rows);
  const rebuilt = await recomputeAffectedPeriods({
    store,
    station: args.station,
    affectedRanges: corrRes.affected_ranges,
  });
  const queryOut = await getWeatherSummaries({
    store,
    station: args.station,
    periodKind: args.periodKind,
    period: args.period,
  });
  process.stdout.write(`${JSON.stringify({ rebuilt, query: queryOut }, null, 2)}\n`);
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch(err => {
    process.stderr.write(`${err?.message || String(err)}\n`);
    process.exit(1);
  });
}
