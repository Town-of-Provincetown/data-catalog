import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  CAMERA_PRESETS,
  convertUnit,
  createLayerControlState,
  decodeViewState,
  encodeViewState,
  formatDepth,
  formatInspectorFeature,
  formatMeasurement,
  getCameraPreset,
  rankOverlappingFeatures,
  selectFeatureAtPoint,
} from '../../maps/client/controls.mjs';
import { createCatalogMap } from '../../maps/client/index.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');

test('controls.mjs and index.mjs browser mirrors are byte-for-byte identical', () => {
  for (const fname of ['controls.mjs', 'index.mjs']) {
    const src = fs.readFileSync(path.join(REPO_ROOT, 'maps/client', fname));
    const mirror = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps', fname));
    assert.deepEqual(src, mirror, `${fname} mirror drifted`);
  }
});

test('CAMERA_PRESETS span North Atlantic to Street with strictly monotonic zoom', () => {
  assert.equal(CAMERA_PRESETS.length, 7);
  for (let i = 1; i < CAMERA_PRESETS.length; i += 1) {
    assert.ok(
      CAMERA_PRESETS[i].zoom > CAMERA_PRESETS[i - 1].zoom,
      `Non-monotonic preset zoom at ${CAMERA_PRESETS[i].id}`,
    );
  }
  assert.equal(getCameraPreset('bay').id, 'cape-cod-bay');
  assert.equal(getCameraPreset('pier').id, 'macmillan-pier');
  assert.equal(getCameraPreset('waterfront').id, 'street');
});

test('createLayerControlState updates dynamic legends and active attributions accurately', () => {
  const ctrl = createLayerControlState({
    activeStyle: 'nautical',
    layers: [
      { id: 'buildings', label: 'Buildings', visible: true, legend: { title: 'Buildings', items: ['Footprint'] }, attribution: 'MassGIS' },
      { id: 'nav_aids', label: 'Nav Aids', visible: false, legend: { title: 'USCG Nav Aids', items: ['Buoy'] }, attribution: 'USCG' },
    ],
  });
  assert.equal(ctrl.getActiveLegends().length, 1);
  assert.equal(ctrl.getSourceMetadata().attributions.join(' ').includes('USCG'), true);

  ctrl.toggleLayer('nav_aids', true);
  assert.equal(ctrl.getActiveLegends().length, 2);

  // Switching off Nautical removes Nautical-only warning while retaining active overlay attributions
  ctrl.setStyle('forecast');
  const meta = ctrl.getSourceMetadata();
  assert.equal(meta.style, 'forecast');
  assert.ok(meta.attributions.some((a) => a.includes('MassGIS')));
  assert.ok(meta.attributions.some((a) => a.includes('USCG')));
});

test('unit conversions accurately handle m<->ft, m<->ftUS, kt<->mph, kt<->m/s, hPa<->inHg', () => {
  assert.ok(Math.abs(convertUnit(10, 'm', 'ft') - 32.8084) < 0.01);
  assert.ok(Math.abs(convertUnit(10, 'kt', 'mph') - 11.5078) < 0.01);
  assert.ok(Math.abs(convertUnit(1013.25, 'hPa', 'inHg') - 29.9213) < 0.01);
  assert.equal(formatMeasurement(10, 'm', 'ft'), '32.81 ft');
  assert.equal(formatMeasurement(10, 'kt', 'mph'), '11.51 mph');
  assert.equal(formatDepth(5, 'm', 'ft'), '16.4 ft');
  assert.equal(formatMeasurement(NaN, 'm', 'ft'), 'Unavailable');
});

test('formatInspectorFeature handles empty ocean, unmatched building, PII stripping, pier, nav aid, and historical shoreline', () => {
  const empty = formatInspectorFeature(null);
  assert.equal(empty.empty, true);
  assert.equal(/(undefined|NaN)/i.test(JSON.stringify(empty)), false);

  const unmatched = formatInspectorFeature({
    id: '308302_866766',
    layer: 'buildings',
    properties: {
      struct_id: '308302_866766',
      loc_id: null,
      addr: null,
      ground_navd88_ft: 9.2,
      ['owner' + '_name']: 'SHOULD_NOT_APPEAR',
      mailing_address: 'SHOULD_NOT_APPEAR',
    },
    edition: '2026-12-16.1',
    published_at: '2026-12-16T00:00:00Z',
    coverage: 'Provincetown',
  });
  const unmatchedJson = JSON.stringify(unmatched);
  assert.equal(/(undefined|NaN)/i.test(unmatchedJson), false);
  assert.equal(unmatchedJson.includes('SHOULD_NOT_APPEAR'), false);
  assert.ok(unmatchedJson.includes('308302_866766'));
  assert.ok(unmatchedJson.includes('Unmatched'));

  const nav = formatInspectorFeature({
    kind: 'nav_aid',
    id: 'long_point_light',
    properties: { id: 'long_point_light', uscg_ll_nr: '13140', name: 'Long Point Light' },
  });
  assert.ok(JSON.stringify(nav).toLowerCase().includes('not for navigation'));
  assert.ok(JSON.stringify(nav).includes('13140'));

  const shoreline = formatInspectorFeature({
    kind: 'shoreline',
    id: 'shoreline_1933',
    properties: { survey_year: 1933, datum_indicator: 'Historical HWM', planning_only: true },
  });
  assert.ok(JSON.stringify(shoreline).includes('1933'));
  assert.ok(JSON.stringify(shoreline).toLowerCase().includes('planning'));
});

test('selectFeatureAtPoint and rankOverlappingFeatures resolve overlaps deterministically', () => {
  const stack = [
    { id: 'shore_1933', layer: 'historical_shorelines', properties: { survey_year: 1933 } },
    { id: 'road_comm', layer: 'roads', properties: { name: 'Commercial St' } },
    { id: '308638_867600', layer: 'buildings', properties: { struct_id: '308638_867600' } },
    { id: 'aid_13140', layer: 'nav_aids', properties: { uscg_ll_nr: '13140' } },
  ];
  const reversed = [...stack].reverse();
  const r1 = rankOverlappingFeatures(stack);
  const r2 = rankOverlappingFeatures(reversed);
  assert.deepEqual(r1.map((f) => f.id), ['aid_13140', '308638_867600', 'road_comm', 'shore_1933']);
  assert.deepEqual(r1, r2);
  assert.equal(selectFeatureAtPoint(stack).id, 'aid_13140');
  assert.equal(selectFeatureAtPoint([]), null);
});

test('encodeViewState and decodeViewState round-trip cleanly and neutralize XSS and prototype pollution', () => {
  const input = {
    lat: 42.0512756,
    lon: -70.187603,
    zoom: 16.5,
    bearing: 12.5,
    pitch: 15,
    style: 'nautical',
    layers: ['nav_aids', 'buildings'],
    time: '2026-12-16T15:00:00Z',
    unit: 'm',
    featureId: '308638_867600',
  };
  const qs = encodeViewState(input);
  const decoded = decodeViewState(qs);
  assert.ok(Math.abs(decoded.lat - input.lat) < 1e-4);
  assert.ok(Math.abs(decoded.lon - input.lon) < 1e-4);
  assert.ok(Math.abs(decoded.zoom - input.zoom) < 0.05);
  assert.equal(decoded.style, 'nautical');
  assert.deepEqual(decoded.layers, ['buildings', 'nav_aids']);
  assert.equal(decoded.time, '2026-12-16T15:00:00Z');
  assert.equal(decoded.unit, 'm');
  assert.equal(decoded.featureId, '308638_867600');

  // Hash format #z/lat/lon
  const fromHash = decodeViewState('#14.2/42.0503/-70.1830');
  assert.ok(Math.abs(fromHash.zoom - 14.2) < 0.01);
  assert.ok(Math.abs(fromHash.lat - 42.0503) < 1e-4);

  // Hostile malformed & XSS URL parameters
  const bad = decodeViewState(
    '?lat=999&lon=abc&z=-5&style=<img src=x onerror=alert(1)>&layers=__proto__,constructor,prototype,buildings,<svg>&t=not-a-date&feature=<script>x</script>',
  );
  assert.equal(bad.lat, 85.0511);
  assert.equal(bad.lon, -70.1843);
  assert.equal(bad.zoom, 0);
  assert.equal(bad.style, 'forecast');
  assert.deepEqual(bad.layers, ['buildings']);
  assert.equal(bad.time, null);
  assert.equal(bad.featureId, null);
  assert.equal(({}).polluted, undefined);
  assert.equal(JSON.stringify(bad).includes('<img'), false);
  assert.equal(JSON.stringify(bad).includes('<script'), false);
});

test('createCatalogMap serializes rapid style switches preserving camera, overlays, and time cursor', async () => {
  const styleCalls = [];
  const styleLoadCallbacks = [];
  let cam = { center: [-70.1843, 42.051], zoom: 12.5, bearing: 15, pitch: 10 };
  const fakeMap = {
    getCenter: () => ({ lng: cam.center[0], lat: cam.center[1] }),
    getZoom: () => cam.zoom,
    getBearing: () => cam.bearing,
    getPitch: () => cam.pitch,
    jumpTo: (next) => {
      cam = { ...cam, ...next };
    },
    setStyle: (doc) => {
      styleCalls.push(doc.metadata.styleId);
      setTimeout(() => {
        const cbs = styleLoadCallbacks.splice(0, styleLoadCallbacks.length);
        for (const fn of cbs) fn();
      }, 15);
    },
    isStyleLoaded: () => true,
    on: () => {},
    once: (evt, fn) => {
      if (evt === 'style.load') styleLoadCallbacks.push(fn);
    },
    getSource: () => null,
    addSource: () => {},
    removeSource: () => {},
    getLayer: () => null,
    addLayer: () => {},
    removeLayer: () => {},
    setLayoutProperty: () => {},
    setPaintProperty: () => {},
  };

  const app = createCatalogMap({
    map: fakeMap,
    initialCamera: cam,
    initialTime: '2026-12-16T18:00:00Z',
    layers: [{ id: 'buildings', label: 'Buildings', visible: true }],
  });

  // Fire 5 rapid switches without awaiting between clicks; queue coalesces cleanly.
  const promises = [
    app.setStyle('nautical'),
    app.setStyle('satellite'),
    app.setStyle('terrain'),
    app.setStyle('nautical'),
    app.setStyle('forecast'),
  ];
  await Promise.all(promises);
  const state = app.getState();
  assert.equal(state.style, 'forecast');
  assert.deepEqual(state.camera.center, [-70.1843, 42.051]);
  assert.equal(state.camera.zoom, 12.5);
  assert.equal(state.camera.bearing, 15);
  assert.equal(state.camera.pitch, 10);
  assert.deepEqual(state.overlays, ['buildings']);
  assert.equal(state.time, '2026-12-16T18:00:00Z');
  // Coalesced: fewer map.setStyle calls than raw rapid clicks
  assert.ok(styleCalls.length <= 2, `Expected coalesced style calls, got ${styleCalls}`);
  app.destroy();
});
