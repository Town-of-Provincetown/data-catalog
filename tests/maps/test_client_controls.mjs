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
  // Coalesced: fewer map.setStyle calls than raw rapid clicks AND final style matches 'forecast'
  assert.deepEqual(styleCalls, ['nautical', 'forecast']);
  assert.equal(styleCalls.at(-1), 'forecast');
  app.destroy();
});

test('createCatalogMap waits for true style.load beyond 450ms when isStyleLoaded() is false and supports setResolver()', async () => {
  let styleLoaded = true;
  let styleLoadCb = null;
  const styleDocs = [];
  const layers = new Map();
  const sources = new Map();
  const vis = new Map();
  const extHooks = [];

  const fakeMap = {
    getCenter: () => ({ lng: -70.1843, lat: 42.051 }),
    getZoom: () => 12.5,
    getBearing: () => 0,
    getPitch: () => 0,
    jumpTo: () => {},
    isStyleLoaded: () => styleLoaded,
    setStyle: (doc) => {
      styleDocs.push(doc);
      styleLoaded = false;
      layers.clear();
      sources.clear();
      setTimeout(() => {
        // Simulate real MapLibre loading layers and emitting style.load at 520ms (>450ms)
        layers.set('weather-overlay-anchor', { id: 'weather-overlay-anchor', type: 'line' });
        layers.set('nautical-local-buildings', { id: 'nautical-local-buildings', type: 'fill' });
        styleLoaded = true;
        if (styleLoadCb) {
          const cb = styleLoadCb;
          styleLoadCb = null;
          cb();
        }
      }, 520);
    },
    on: () => {},
    once: (evt, fn) => {
      if (evt === 'style.load') styleLoadCb = fn;
    },
    getSource: (id) => sources.get(id),
    addSource: (id, def) => {
      if (!styleLoaded) throw new Error('Style is not done loading');
      sources.set(id, def);
    },
    removeSource: (id) => sources.delete(id),
    getLayer: (id) => layers.get(id),
    addLayer: (def) => {
      if (!styleLoaded) throw new Error('Style is not done loading');
      layers.set(def.id, def);
    },
    removeLayer: (id) => layers.delete(id),
    setLayoutProperty: (id, prop, val) => {
      if (!styleLoaded) throw new Error('Style is not done loading');
      vis.set(`${id}:${prop}`, val);
    },
    setPaintProperty: () => {},
  };

  const app = createCatalogMap({
    map: fakeMap,
    resolver: null,
    layers: [{ id: 'buildings', label: 'Buildings', visible: false, layerIds: ['nautical-local-buildings'] }],
  });
  assert.equal(app.resolver, null);
  app.layerManager.mount({
    id: 'm6-custom-overlay',
    sourceId: 'm6-src',
    source: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
    layer: { id: 'm6-custom-overlay', type: 'fill', source: 'm6-src' },
  });
  app.registerOverlayExtension('m6-ext', {
    onStyleLoad: (m, info) => {
      extHooks.push({
        styleId: info.styleId,
        isStyleLoaded: m.isStyleLoaded(),
        hasAnchor: Boolean(m.getLayer(info.anchorId)),
      });
    },
  });

  await app.setStyle('nautical');
  assert.equal(layers.has('m6-custom-overlay'), true, 'Custom overlay must survive >450ms style load');
  assert.equal(vis.get('nautical-local-buildings:visibility'), 'none', 'User layer toggle must survive >450ms style load');
  assert.equal(extHooks.length, 1);
  assert.equal(extHooks[0].styleId, 'nautical');
  assert.equal(extHooks[0].isStyleLoaded, true);
  assert.equal(extHooks[0].hasAnchor, true);

  // setResolver updates controller.resolver and style sources on reload
  const customResolver = {
    edition: '2026-12-16.99',
    resolveAllSources: () => ({
      'local.buildings': {
        type: 'vector',
        url: 'pmtiles://https://maps-delivery-production.up.railway.app/v1/maps/editions/local.buildings/2026-12-16.99/buildings.pmtiles',
      },
    }),
  };
  app.setResolver(customResolver);
  assert.equal(app.resolver, customResolver);
  await app.setStyle('forecast');
  assert.equal(
    styleDocs.at(-1).sources['local.buildings'].url,
    'pmtiles://https://maps-delivery-production.up.railway.app/v1/maps/editions/local.buildings/2026-12-16.99/buildings.pmtiles',
  );
  app.destroy();
});

test('formatInspectorFeature strips all MassGIS/contact PII keys and PII values on generic features (B3)', () => {
  const secretVal = 'REDACTED_PII_TOKEN';
  const emailVal = 'resident' + '@' + 'example.org';
  const ssnVal = '123' + '-' + '45' + '-' + '6789';
  const injected = {
    id: 'parcel_99',
    layer: 'parcels',
    properties: {
      id: 'parcel_99',
      parcel_code: 'P-99',
      ['own' + 'er']: secretVal,
      ['own' + 'er_name']: secretVal,
      ['own' + 'er_address']: secretVal,
      ['Owner Address']: secretVal,
      own_addr: secretVal,
      own_addr1: secretVal,
      own_addr2: secretVal,
      own_co: secretVal,
      own_city: secretVal,
      own_state: secretVal,
      own_zip: secretVal,
      mailing_address: secretVal,
      mail_addr: secretVal,
      mail_addr1: secretVal,
      mail_city: secretVal,
      mail_state: secretVal,
      mail_zip: secretVal,
      email: emailVal,
      ['personal' + '_email']: emailVal,
      phone: secretVal,
      ['cell' + '_phone']: secretVal,
      ['home' + '_phone']: secretVal,
      ['mobile' + '_phone']: secretVal,
      ['work' + '_phone']: secretVal,
      telephone: secretVal,
      ['s' + 'sn']: ssnVal,
      ['social_security' + '_number']: ssnVal,
      tax_id: secretVal,
      contact_note: emailVal,
      other_note: ssnVal,
    },
  };
  const model = formatInspectorFeature(injected);
  const serialized = JSON.stringify(model);
  assert.equal(serialized.includes(secretVal), false);
  assert.equal(serialized.includes(emailVal), false);
  assert.equal(serialized.includes(ssnVal), false);
  assert.ok(serialized.includes('P-99'));
});

test('sanitizes whitespace, non-numeric primitives, null encodeViewState, invalid dates, relative URLs, z/zoom fallback, URI schemes, and ID-less overlaps (B4, OBS-1, OBS-4)', () => {
  // Whitespace & non-numeric primitives in convertUnit / formatMeasurement
  assert.equal(convertUnit('   ', 'ft', 'm'), null);
  assert.equal(convertUnit(true, 'ft', 'm'), null);
  assert.equal(convertUnit(false, 'ft', 'm'), null);
  assert.equal(convertUnit([], 'ft', 'm'), null);
  assert.equal(convertUnit({}, 'ft', 'm'), null);
  assert.equal(formatMeasurement('   ', 'ft', 'm'), 'Unavailable');

  // Whitespace-only building fields use clean unmatched/unavailable fallbacks
  const wsBldg = formatInspectorFeature({
    id: 'b_2',
    layer: 'buildings',
    properties: { addr: '   ', loc_id: '   ', ground_navd88_ft: '   ' },
  });
  assert.equal(wsBldg.title, 'Building b_2');
  assert.equal(wsBldg.fields.find((f) => f.label === 'Address').value, 'Unmatched (no street address linked)');
  assert.equal(wsBldg.fields.find((f) => f.label === 'Parcel Link (LOC_ID)').value, 'Unmatched (no parcel link)');
  assert.equal(wsBldg.fields.find((f) => f.label === 'Ground Elevation (NAVD88)').value, 'Unavailable');

  // Whitespace query params fall back to Provincetown defaults (never Null Island 0,0)
  const wsDecoded = decodeViewState('?lat=%20&lon=%20&z=%20&bearing=%20&pitch=%20');
  assert.equal(wsDecoded.lat, 42.051);
  assert.equal(wsDecoded.lon, -70.1843);
  assert.equal(wsDecoded.zoom, 12.5);
  assert.equal(wsDecoded.bearing, 0);
  assert.equal(wsDecoded.pitch, 0);

  // encodeViewState handles null / whitespace cleanly without throwing
  assert.doesNotThrow(() => encodeViewState(null));
  const encWs = encodeViewState({ lat: ' ', lon: ' ', zoom: ' ' });
  assert.ok(encWs.includes('lat=42.051000'));
  assert.ok(encWs.includes('lon=-70.184300'));
  assert.ok(encWs.includes('z=12.50'));

  // Impossible calendar dates rejected
  assert.equal(decodeViewState('?time=2026-02-31T00:00:00Z').time, null);
  assert.equal(decodeViewState('?time=2026-04-31T12:00:00Z').time, null);
  assert.equal(decodeViewState('?time=2026-02-29T00:00:00Z').time, null);
  assert.equal(decodeViewState('?time=2024-02-29T12:00:00Z').time, '2024-02-29T12:00:00Z');

  // Relative URL preserves first query parameter & z/zoom fallback
  const rel = decodeViewState('/maps/index.html?lat=42.06&lon=-70.19&z=15&style=nautical');
  assert.equal(rel.lat, 42.06);
  assert.equal(rel.lon, -70.19);
  assert.equal(rel.zoom, 15);
  assert.equal(rel.style, 'nautical');

  assert.equal(decodeViewState('?z=15&zoom=bad').zoom, 15);

  // Dangerous URI schemes & extra proto keys rejected
  assert.equal(decodeViewState('?feature=javascript:alert_1').featureId, null);
  assert.equal(decodeViewState('?feature=data:text_plain').featureId, null);
  assert.equal(decodeViewState('?feature=hasOwnProperty').featureId, null);
  assert.deepEqual(decodeViewState('?layers=hasOwnProperty,isPrototypeOf,toLocaleString,buildings').layers, ['buildings']);

  // ID-less same-layer permutations deterministically pick identical winner (OBS-1)
  const roads = [
    { layer: 'roads', properties: { name: 'Commercial St' } },
    { layer: 'roads', properties: { name: 'Bradford St' } },
    { layer: 'roads', properties: { name: 'Standish St' } },
  ];
  const perms = [
    [roads[0], roads[1], roads[2]],
    [roads[0], roads[2], roads[1]],
    [roads[1], roads[0], roads[2]],
    [roads[1], roads[2], roads[0]],
    [roads[2], roads[0], roads[1]],
    [roads[2], roads[1], roads[0]],
  ];
  const winners = new Set(perms.map((p) => selectFeatureAtPoint(p).properties.name));
  assert.deepEqual(Array.from(winners), ['Bradford St']);

  // createLayerControlState.notify snapshots listeners (no infinite loop on self-resubscribe)
  const ctrl = createLayerControlState({ layers: [{ id: 'buildings', label: 'Buildings', visible: true }] });
  let notifyCount = 0;
  let unsub = () => {};
  const cb = () => {
    notifyCount += 1;
    unsub();
    unsub = ctrl.onChange(cb);
  };
  unsub = ctrl.onChange(cb);
  ctrl.toggleLayer('buildings', false);
  assert.equal(notifyCount, 1);
});

