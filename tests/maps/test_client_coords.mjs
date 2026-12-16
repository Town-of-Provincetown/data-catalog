import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import * as coords from '../../maps/client/coords.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');
const CONTROL_POINTS_DOC = JSON.parse(
  fs.readFileSync(path.join(REPO_ROOT, 'standards/reference/control-points.json'), 'utf8'),
);

test('coords.mjs browser mirror is byte-for-byte identical', () => {
  const src = fs.readFileSync(path.join(REPO_ROOT, 'maps/client/coords.mjs'));
  const mirror = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/coords.mjs'));
  assert.deepEqual(src, mirror);
});

test('all 6 control-points.json landmarks meet <=0.001 ftUS and <=1e-7 deg tolerances', () => {
  const points = CONTROL_POINTS_DOC.control_points;
  assert.equal(points.length, 6);

  for (const pt of points) {
    const [lon, lat] = pt.epsg4326_lonlat;
    const [eRef, nRef] = pt.epsg2249_ftus;
    const [eMRef, nMRef] = pt.epsg26986_m;
    const [townXRef, townZRef] = pt.macmillan_town_xz_ft;
    const [pierXRef, pierZRef] = pt.macmillan_pier_xz_ft;

    const [eGot, nGot] = coords.wgs84ToEpsg2249(lon, lat);
    const errFt = Math.hypot(eGot - eRef, nGot - nRef);
    assert.ok(errFt <= 0.001, `${pt.id}: EPSG:2249 error ${errFt} ftUS > 0.001`);

    const [lonRt, latRt] = coords.epsg2249ToWgs84(eRef, nRef);
    assert.ok(Math.abs(lonRt - lon) <= 1e-7, `${pt.id}: lon inverse error ${Math.abs(lonRt - lon)}`);
    assert.ok(Math.abs(latRt - lat) <= 1e-7, `${pt.id}: lat inverse error ${Math.abs(latRt - lat)}`);

    const [mx, my] = coords.wgs84ToWebMercator(lon, lat);
    const [lonM, latM] = coords.webMercatorToWgs84(mx, my);
    assert.ok(Math.abs(lonM - lon) <= 1e-10, `${pt.id}: 3857 lon round-trip drift`);
    assert.ok(Math.abs(latM - lat) <= 1e-10, `${pt.id}: 3857 lat round-trip drift`);

    const [e2249FromM, n2249FromM] = coords.epsg26986ToEpsg2249(eMRef, nMRef);
    assert.ok(Math.hypot(e2249FromM - eRef, n2249FromM - nRef) <= 0.001, `${pt.id}: 26986->2249 drift`);

    const [eMBack, nMBack] = coords.epsg2249ToEpsg26986(eRef, nRef);
    assert.ok(Math.hypot(eMBack - eMRef, nMBack - nMRef) <= 0.001, `${pt.id}: 2249->26986 drift`);

    const [tx, tz] = coords.epsg2249ToTownWorld(eRef, nRef);
    assert.ok(Math.hypot(tx - townXRef, tz - townZRef) <= 0.001, `${pt.id}: town world drift`);
    const [eFromTown, nFromTown] = coords.townWorldToEpsg2249(tx, tz);
    assert.ok(Math.hypot(eFromTown - eRef, nFromTown - nRef) <= 1e-6);

    const [px, pz] = coords.townWorldToPierLocal(tx, tz);
    assert.ok(Math.hypot(px - pierXRef, pz - pierZRef) <= 0.001, `${pt.id}: pier local drift`);
    const [txBack, tzBack] = coords.pierLocalToTownWorld(px, pz);
    assert.ok(Math.hypot(txBack - tx, tzBack - tz) <= 1e-6);

    // Verify generic transform() across all 4 CRSs.
    const [tE, tN] = coords.transform('EPSG:4326', 'EPSG:2249', [lon, lat]);
    assert.ok(Math.hypot(tE - eRef, tN - nRef) <= 0.001);
    const [tLon, tLat] = coords.transform('EPSG:2249', 'EPSG:4326', [tE, tN]);
    assert.ok(Math.abs(tLon - lon) <= 1e-7 && Math.abs(tLat - lat) <= 1e-7);
  }
});

test('guards against international foot (+6.043 ft) horizontal shift', () => {
  const origin = CONTROL_POINTS_DOC.control_points.find((p) => p.id === 'macmillan_pier_origin');
  const [eM, nM] = origin.epsg26986_m;
  const [surveyE, surveyN] = coords.epsg26986ToEpsg2249(eM, nM);
  const intlE = eM / 0.3048;
  const intlN = nM / 0.3048;
  const shift = Math.hypot(intlE - surveyE, intlN - surveyN);
  assert.ok(Math.abs(shift - 6.0428) < 0.01, `Expected ~6.043 ft international foot delta, got ${shift}`);
});

test('non-finite & non-numeric inputs throw RangeError or TypeError', () => {
  const badPairs = [
    [NaN, 42.05],
    [-70.18, NaN],
    [Infinity, 42.05],
    [-70.18, -Infinity],
    ['-70.18', 42.05],
    [-70.18, null],
  ];
  for (const [x, y] of badPairs) {
    assert.throws(() => coords.wgs84ToEpsg2249(x, y), (e) => e instanceof RangeError || e instanceof TypeError);
    assert.throws(() => coords.epsg2249ToWgs84(x, y), (e) => e instanceof RangeError || e instanceof TypeError);
    assert.throws(() => coords.wgs84ToWebMercator(x, y), (e) => e instanceof RangeError || e instanceof TypeError);
    assert.throws(() => coords.webMercatorToWgs84(x, y), (e) => e instanceof RangeError || e instanceof TypeError);
  }
});

test('Web Mercator poles clamp cleanly to finite bounds', () => {
  const [xN, yN] = coords.wgs84ToWebMercator(0, 90);
  const [xS, yS] = coords.wgs84ToWebMercator(0, -90);
  assert.equal(xN, 0);
  assert.equal(xS, 0);
  assert.ok(Number.isFinite(yN) && yN > 20037500 && yN < 20037510);
  assert.ok(Number.isFinite(yS) && yS < -20037500 && yS > -20037510);
});

test('outside New England HARN grid uses zero-shift fallback cleanly', () => {
  const [e, n] = coords.wgs84ToEpsg2249(-80.0, 35.0);
  assert.ok(Number.isFinite(e) && Number.isFinite(n));
  const [lon, lat] = coords.epsg2249ToWgs84(e, n);
  assert.ok(Math.abs(lon - -80.0) < 1e-10);
  assert.ok(Math.abs(lat - 35.0) < 1e-10);
});

test('HARN grid boundary edges and corners converge to <=1e-13 deg without oscillation', () => {
  const boundaryPts = [
    [-75.0, 43.0],
    [-69.0, 40.0],
    [-69.0, 43.0],
    [-75.0, 40.0],
    [-75.0, 46.0],
    [-69.0, 46.0],
    [-71.5, 45.999999999],
    [-69.000000001, 42.5],
    [-74.999999999, 42.5],
    [-71.5, 40.000000001],
  ];
  for (const [lon, lat] of boundaryPts) {
    const [e, n] = coords.wgs84ToEpsg2249(lon, lat);
    const [lonRt, latRt] = coords.epsg2249ToWgs84(e, n);
    assert.ok(
      Math.abs(lonRt - lon) <= 1e-13 && Math.abs(latRt - lat) <= 1e-13,
      `Boundary point (${lon}, ${lat}) drift=(${lonRt - lon}, ${latRt - lat})`,
    );
  }
});

test('wrapped longitudes normalize into [-180, 180] and South Pole singularity throws RangeError', () => {
  const [eNorm, nNorm] = coords.wgs84ToEpsg2249(-70.1843, 42.05);
  const [eWrap, nWrap] = coords.wgs84ToEpsg2249(289.8157, 42.05);
  assert.ok(Math.hypot(eWrap - eNorm, nWrap - nNorm) <= 1e-6);

  const [mxNorm, myNorm] = coords.wgs84ToWebMercator(-70.1843, 42.05);
  const [mxWrap, myWrap] = coords.wgs84ToWebMercator(289.8157, 42.05);
  assert.ok(Math.hypot(mxWrap - mxNorm, myWrap - myNorm) <= 1e-6);

  assert.throws(() => coords.wgs84ToEpsg2249(-70.18, -90), RangeError);
  assert.throws(() => coords.wgs84ToEpsg2249(-70.18, -89.9999995), RangeError);
});

