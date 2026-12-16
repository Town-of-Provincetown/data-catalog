import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  DEFAULT_STYLE_ID,
  STYLE_CATALOG,
  STYLE_IDS,
  WEATHER_OVERLAY_ANCHOR_ID,
  applyDepthUnit,
  buildStyle,
  getStyleMetadata,
  isImageryProviderUrl,
  isReliefProviderUrl,
} from '../../maps/client/styles.mjs';
import { createCatalogResolver } from '../../maps/client/resolver.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');

test('styles.mjs browser mirror is byte-for-byte identical', () => {
  const src = fs.readFileSync(path.join(REPO_ROOT, 'maps/client/styles.mjs'));
  const mirror = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/styles.mjs'));
  assert.deepEqual(src, mirror);
});

test('all 4 styles emit valid MapLibre v8 specs with zero dangling sources and distinct stacks', () => {
  assert.equal(DEFAULT_STYLE_ID, 'forecast');
  assert.deepEqual(STYLE_IDS, ['forecast', 'nautical', 'satellite', 'terrain']);

  const manifest = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/manifest.json'), 'utf8'));
  const resolver = createCatalogResolver(manifest);

  const stacks = new Set();
  for (const id of STYLE_IDS) {
    for (const opts of [{}, { resolver }]) {
      const style = buildStyle(id, opts);
      assert.equal(style.version, 8);
      assert.ok(Object.keys(style.sources).length > 0);
      assert.ok(style.layers.length > 0);

      for (const layer of style.layers) {
        if (layer.source) {
          assert.ok(layer.source in style.sources, `${id}: dangling source ${layer.source} on ${layer.id}`);
        }
        assert.notEqual(
          layer.layout?.['text-allow-overlap'],
          true,
          `${id}: layer ${layer.id} must never enable text-allow-overlap: true`,
        );
      }
    }
    const s = buildStyle(id, {});
    stacks.add(JSON.stringify(s.layers.map((l) => l.id)));
  }
  assert.equal(stacks.size, 4, 'All 4 styles must produce distinct layer stacks');
});

test('Forecast style places weather-overlay-anchor strictly before all haloed symbol labels', () => {
  const style = buildStyle('forecast', {});
  const layers = style.layers;
  const anchorIdx = layers.findIndex((l) => l.id === WEATHER_OVERLAY_ANCHOR_ID);
  assert.ok(anchorIdx >= 0, 'Missing weather-overlay-anchor in Forecast style');

  const fillOrRaster = layers
    .map((l, i) => (l.type === 'fill' || l.type === 'raster' ? i : -1))
    .filter((i) => i >= 0);
  const symbols = layers.map((l, i) => (l.type === 'symbol' ? i : -1)).filter((i) => i >= 0);

  assert.ok(symbols.length > 0);
  assert.ok(Math.min(...symbols) > Math.max(...fillOrRaster), 'All symbol layers must sit above fill/raster layers');
  assert.ok(Math.min(...symbols) > anchorIdx, 'All symbol layers must sit above weather-overlay-anchor');

  for (const idx of symbols) {
    const paint = layers[idx].paint || {};
    assert.ok(paint['text-halo-color'], `${layers[idx].id} missing text-halo-color`);
    assert.ok(paint['text-halo-width'] > 0, `${layers[idx].id} missing text-halo-width`);
  }
});

test('Nautical style exposes Not for navigation warning and client-side ft/m depth unit switch', () => {
  const style = buildStyle('nautical', { depthUnit: 'ft' });
  const meta = getStyleMetadata('nautical');
  assert.ok(meta.warning.toLowerCase().includes('not for navigation'));
  assert.ok(JSON.stringify(style).toLowerCase().includes('not for navigation'));

  const updates = [];
  const fakeMap = {
    getLayer: (id) => (id === 'nautical-soundg-label' ? { id } : null),
    setLayoutProperty: (id, prop, val) => updates.push({ id, prop, val }),
  };
  assert.equal(applyDepthUnit(fakeMap, 'm'), 'm');
  assert.equal(applyDepthUnit(fakeMap, 'ft'), 'ft');
  assert.equal(updates.length, 2);
  assert.ok(JSON.stringify(updates[0].val).includes(' m'));
  assert.ok(JSON.stringify(updates[1].val).includes(' ft'));
});

test('Satellite direct-access providers, Terrain NAVD88 metadata, and invalid style fallback', () => {
  const sat = buildStyle('satellite', {});
  assert.ok('imagery.satellite-gibs-bluemarble' in sat.sources);
  assert.ok('imagery.satellite-eox-s2cloudless' in sat.sources);
  assert.ok('imagery.aerial-massgis-2023' in sat.sources);
  assert.ok(
    sat.metadata.disclaimers.some((d) => d.includes('+4.35 ft NAVD88')),
    'Satellite style must carry Spring 2023 ortho water-level disclaimer',
  );
  assert.equal(isImageryProviderUrl('https://tiles.arcgis.com/tiles/x/1/2/3'), true);
  assert.equal(isImageryProviderUrl('https://tiles.maps.eox.at/wmts/x.jpg'), true);
  assert.equal(isImageryProviderUrl('https://gibs.earthdata.nasa.gov/wmts/x.jpeg'), true);
  assert.equal(isImageryProviderUrl('https://maps-delivery-production.up.railway.app/x.pmtiles'), false);

  const satFallback = buildStyle('satellite', { imageryUnavailable: true });
  const gibsLayer = satFallback.layers.find((l) => l.id === 'imagery-gibs-bluemarble');
  assert.equal(gibsLayer.paint['raster-opacity'], 0);

  const terrain = buildStyle('terrain', {});
  assert.ok(terrain.metadata.warning.includes('NAVD88'));
  assert.ok(terrain.metadata.warning.toLowerCase().includes('not for navigation'));
  assert.equal(isReliefProviderUrl('https://example.com/topobathy-terrarium.pmtiles'), true);

  const fallback = buildStyle('bogus_nonexistent_style_key', {});
  assert.equal(fallback.metadata.styleId, 'forecast');
  assert.equal(fallback.metadata.fallbackApplied, true);
  assert.equal(STYLE_CATALOG.forecast.id, 'forecast');
});

test('Nautical soundings read S-57 VALSOU with DEPTH fallback, strictly filter non-numeric values, and guard DRVAL2', () => {
  const styleFt = buildStyle('nautical', { depthUnit: 'ft' });
  const soundg = styleFt.layers.find((l) => l.id === 'nautical-soundg-label');
  assert.ok(soundg, 'Missing nautical-soundg-label layer');

  const expectedValidField = (field) => [
    'any',
    ['==', ['typeof', ['get', field]], 'number'],
    [
      'all',
      ['==', ['typeof', ['get', field]], 'string'],
      ['!=', ['get', field], ''],
      ['!=', ['to-number', ['get', field], -999999], -999999],
    ],
  ];
  assert.deepEqual(soundg.filter, ['any', expectedValidField('VALSOU'), expectedValidField('DEPTH')]);

  const textExprJson = JSON.stringify(soundg.layout['text-field']);
  assert.ok(textExprJson.includes('"VALSOU"'), 'Sounding text-field must read S-57 VALSOU');
  assert.ok(textExprJson.includes('"DEPTH"'), 'Sounding text-field must keep DEPTH fallback');
  assert.ok(
    textExprJson.includes('"case"') && textExprJson.includes('"typeof"'),
    `Expected strict numeric case/typeof expression in sounding text-field, got ${textExprJson}`,
  );

  const depare = styleFt.layers.find((l) => l.id === 'nautical-depare-fill');
  assert.ok(depare, 'Missing nautical-depare-fill layer');
  const depareExpr = depare.paint['fill-color'];
  assert.equal(depareExpr[0], 'step');
  assert.equal(depareExpr[1][0], 'case');
  assert.ok(
    JSON.stringify(depareExpr[1]).includes('"typeof"') && JSON.stringify(depareExpr[1]).includes('999'),
    `Expected strict numeric case/typeof fallback to 999 on DRVAL2, got ${JSON.stringify(depareExpr)}`,
  );

  // Pure expression evaluator verifying MapLibre 5.1.0 semantics on all 15 soundg & 9 depare cases
  const evalExpr = (expr, props) => {
    if (!Array.isArray(expr)) return expr;
    const [op, ...args] = expr;
    if (op === 'get') return Object.prototype.hasOwnProperty.call(props, args[0]) ? props[args[0]] : null;
    if (op === 'typeof') {
      const v = evalExpr(args[0], props);
      if (v === null || v === undefined) return 'null';
      return typeof v;
    }
    if (op === '==') return evalExpr(args[0], props) === evalExpr(args[1], props);
    if (op === '!=') return evalExpr(args[0], props) !== evalExpr(args[1], props);
    if (op === 'all') return args.every((a) => Boolean(evalExpr(a, props)));
    if (op === 'any') return args.some((a) => Boolean(evalExpr(a, props)));
    if (op === 'to-number') {
      for (const a of args) {
        const v = evalExpr(a, props);
        if (typeof v === 'number' && Number.isFinite(v)) return v;
        if (typeof v === 'boolean') return v ? 1 : 0;
        if (typeof v === 'string') {
          const n = Number(v);
          if (Number.isFinite(n)) return n;
        }
      }
      throw new Error('to-number failed without fallback');
    }
    if (op === 'case') {
      for (let i = 0; i < args.length - 1; i += 2) {
        if (evalExpr(args[i], props)) return evalExpr(args[i + 1], props);
      }
      return evalExpr(args[args.length - 1], props);
    }
    if (op === '*') return evalExpr(args[0], props) * evalExpr(args[1], props);
    if (op === '/') return evalExpr(args[0], props) / evalExpr(args[1], props);
    if (op === 'round') return Math.round(evalExpr(args[0], props));
    if (op === 'to-string') return String(evalExpr(args[0], props));
    if (op === 'concat') return args.map((a) => String(evalExpr(a, props))).join('');
    if (op === 'step') {
      const input = evalExpr(args[0], props);
      let out = args[1];
      for (let i = 2; i < args.length; i += 2) {
        if (input >= args[i]) out = args[i + 1];
      }
      return out;
    }
    throw new Error(`Unsupported op in test evaluator: ${op}`);
  };

  const soundgCases = [
    [{ VALSOU: 10 }, true, '33 ft'],
    [{ DEPTH: 5 }, true, '16 ft'],
    [{ VALSOU: 3, DEPTH: 10 }, true, '10 ft'],
    [{ VALSOU: 0 }, true, '0 ft'],
    [{ VALSOU: null, DEPTH: 5 }, true, '16 ft'],
    [{ VALSOU: null, DEPTH: null }, false, null],
    [{}, false, null],
    [{ VALSOU: 'abc' }, false, null],
    [{ VALSOU: '' }, false, null],
    [{ VALSOU: '', DEPTH: 10 }, true, '33 ft'],
    [{ DEPTH: 'abc' }, false, null],
    [{ DEPTH: '' }, false, null],
    [{ VALSOU: '4.5' }, true, '15 ft'],
    [{ VALSOU: true }, false, null],
    [{ VALSOU: false }, false, null],
  ];
  for (const [props, expectKeep, expectText] of soundgCases) {
    const keep = evalExpr(soundg.filter, props);
    assert.equal(keep, expectKeep, `soundg filter mismatch for ${JSON.stringify(props)}`);
    if (expectKeep) {
      assert.equal(evalExpr(soundg.layout['text-field'], props), expectText, `soundg text mismatch for ${JSON.stringify(props)}`);
    }
  }

  const depareCases = [
    [{ DRVAL2: 1 }, '#d2e4eb'],
    [{ DRVAL2: 0 }, '#d2e4eb'],
    [{ DRVAL2: 3 }, '#dfedf2'],
    [{ DRVAL2: 7 }, '#edf4f6'],
    [{ DRVAL2: 15 }, '#f6f9f9'],
    [{ DRVAL2: '4.5' }, '#dfedf2'],
    [{ DRVAL2: null }, '#f6f9f9'],
    [{ DRVAL2: 'abc' }, '#f6f9f9'],
    [{ DRVAL2: '' }, '#f6f9f9'],
    [{ DRVAL2: false }, '#f6f9f9'],
    [{ DRVAL2: true }, '#f6f9f9'],
    [{}, '#f6f9f9'],
  ];
  for (const [props, expectColor] of depareCases) {
    assert.equal(evalExpr(depareExpr, props), expectColor, `depare color mismatch for ${JSON.stringify(props)}`);
  }

  // Depth unit alias normalization (meters / meter -> m)
  const updates = [];
  const fakeMap = {
    getLayer: () => ({ id: 'nautical-soundg-label' }),
    setLayoutProperty: (id, prop, val) => updates.push({ id, prop, val }),
  };
  assert.equal(applyDepthUnit(fakeMap, 'meters'), 'm');
  assert.equal(applyDepthUnit(fakeMap, 'meter'), 'm');
  assert.equal(buildStyle('nautical', { depthUnit: 'meters' }).metadata.depthUnit, 'm');
  assert.ok(JSON.stringify(updates[0].val).includes(' m'));
  assert.ok(JSON.stringify(updates[0].val).includes('"VALSOU"'));
});

test('Satellite fallback uses high-contrast navColor and non-string style IDs flag fallbackApplied', () => {
  const satLive = buildStyle('satellite', { imageryUnavailable: false });
  const navLive = satLive.layers.find((l) => l.id === 'satellite-nav-aids-label');
  assert.equal(navLive.paint['text-color'], '#fef08a');

  const satFallback = buildStyle('satellite', { imageryUnavailable: true });
  const navFallback = satFallback.layers.find((l) => l.id === 'satellite-nav-aids-label');
  assert.equal(navFallback.paint['text-color'], '#0f4c81');

  for (const badNonString of [123, {}, [], true]) {
    const meta = getStyleMetadata(badNonString);
    assert.equal(meta.id, 'forecast');
    assert.equal(meta.fallbackApplied, true, `Expected fallbackApplied=true for ${JSON.stringify(badNonString)}`);
  }
  assert.equal(getStyleMetadata(undefined).fallbackApplied, false);
  assert.equal(getStyleMetadata(null).fallbackApplied, false);
});

