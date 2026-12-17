import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  DEM_UNCERTAINTY_NOTICE,
  EXPOSURE_NOTICE,
  FLOOD_GRID_SPECS,
  VerticalDatumError,
  convertWaterLevel,
  decodeInt16Grid,
  evaluateBuildingExposure,
  evaluateConnectedWater,
  evaluateWaterGaugeIntegrity,
  sampleGridBilinear,
} from '../../maps/client/flood.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');

test('browser/maps/flood.mjs is byte-identical to maps/client/flood.mjs', () => {
  const a = fs.readFileSync(path.join(REPO_ROOT, 'maps/client/flood.mjs'));
  const b = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/flood.mjs'));
  assert.equal(Buffer.compare(a, b), 0);
});

test('#210 Q3b datum conversions and fail-closed VerticalDatumError', () => {
  assert.equal(convertWaterLevel(10.0, 'MLLW', 'NAVD88', { epoch: '1983-2001', lon: -70.1822, lat: 42.0497 }).value_ft, 4.538);
  assert.equal(convertWaterLevel(0.0, 'MLW', 'MLLW', { epoch: '1983-2001' }).value_ft, 0.328);
  assert.equal(convertWaterLevel(0.0, 'NAVD88', 'MLW', { epoch: '1988' }).value_ft, 5.134);
  assert.throws(() => convertWaterLevel(10, 'NGVD29', 'NAVD88'), VerticalDatumError);
  assert.throws(() => convertWaterLevel(10, 'MLLW', 'NAVD88', { lon: -65, lat: 42.05 }), VerticalDatumError);
});

test('#210/-32768 nodata fail-closed bilinear stencil, deduplicated loc_id exposure, and zero simulat substring', () => {
  const makeBuf = (fillRaw, nodataIdx = null) => {
    const buf = new ArrayBuffer(512 * 384 * 2);
    const dv = new DataView(buf);
    for (let i = 0; i < 512 * 384; i += 1) {
      dv.setInt16(i * 2, i === nodataIdx ? -32768 : fillRaw, true);
    }
    return buf;
  };
  const demGrid = decodeInt16Grid(makeBuf(200, 0), FLOOD_GRID_SPECS.core); // 4.0 ft NAVD88
  const reachGrid = decodeInt16Grid(makeBuf(300, null), FLOOD_GRID_SPECS.core); // 6.0 ft NAVD88

  // Cell (0,0) has -32768 nodata -> bilinear stencil at corner must return NaN
  assert.ok(Number.isNaN(sampleGridBilinear(demGrid, -7999, -5999)));

  const disconn = evaluateConnectedWater({
    reachGrid,
    demGrid,
    waterLevelFt: 10.462, // 5.0 ft NAVD88 (< reach 6.0, > dem 4.0)
    datum: 'MLLW',
    x: 0,
    z: 0,
  });
  assert.equal(disconn.disconnected, true);
  assert.equal(disconn.wet, false);

  const exp = evaluateBuildingExposure(
    [
      { struct_id: 'b1', loc_id: 'M_1', x: 0, z: 0, ground_ft: 4.0, total_val: 500000 },
      { struct_id: 'b2', loc_id: 'M_1', x: 100, z: 100, ground_ft: 4.0, total_val: 500000 },
      { struct_id: '308222_864240', loc_id: 'M_2', x: 0, z: 0, ground_ft: 4.0, total_val: 999999 },
      { struct_id: 'dry1', loc_id: 'M_3', x: 200, z: 200, ground_ft: 20.0, total_val: 300000 },
    ],
    {
      coreReachGrid: reachGrid,
      coreDemGrid: demGrid,
      waterLevelFt: 12.462, // 7.0 ft NAVD88
      datum: 'MLLW',
      mode: 'operational',
    },
  );
  assert.equal(exp.flooded_count, 2);
  assert.equal(exp.exposed_parcel_count, 1);
  assert.equal(exp.exposed_total_val_usd, 500000);
  assert.equal(exp.outside_coverage_count, 1);
  assert.deepEqual(exp.outside_coverage_ids, ['308222_864240']);
  assert.equal(exp.exposure_notice, EXPOSURE_NOTICE);
  assert.equal(exp.uncertainty_notice, DEM_UNCERTAINTY_NOTICE);
  assert.equal(/simulat/i.test(JSON.stringify(exp)), false);

  const stale = evaluateWaterGaugeIntegrity({
    observed: { value: 5.0, datum: 'MLLW', valid_time: '2026-12-14T00:00:00Z' },
    nowMs: Date.parse('2026-12-14T01:00:00Z'),
  });
  assert.equal(stale.valid, false);
  assert.equal(stale.status, 'stale');
});
