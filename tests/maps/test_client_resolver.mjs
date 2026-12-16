import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  CatalogAssetNotFoundError,
  CatalogError,
  CatalogManifestError,
  CatalogNetworkError,
  CatalogResolver,
  CatalogRightsError,
  CatalogSchemaVersionError,
  createCatalogResolver,
  createFeatureSelector,
  createLayerManager,
  loadManifest,
  parseManifest,
  registerPmtilesProtocol,
  validateAssetUrl,
  validateManifest,
} from '../../maps/client/resolver.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, '../..');

function makeFixtureManifest() {
  return {
    schema_version: 1,
    manifest_id: 'ptown-test',
    edition: '2026-12-16.5',
    published_at: '2026-12-16T17:38:00Z',
    assets: [
      {
        id: 'basemap.global',
        edition: '2026-12-16.1',
        kind: 'vector',
        format: 'pmtiles',
        encoding: 'mvt',
        delivery_mode: 'hosted',
        url: 'https://maps-delivery-production.up.railway.app/v1/maps/editions/basemap.global/2026-12-16.1/global.pmtiles',
        sha256: 'a'.repeat(64),
        size_bytes: 1024,
        bounds: [-180, -85.0511, 180, 85.0511],
        minzoom: 0,
        maxzoom: 5,
        rights: { access: 'public', redistribution: 'permitted', attribution: 'Natural Earth' },
      },
      {
        id: 'local.pier',
        edition: '2026-12-16.1',
        kind: 'geojson',
        format: 'geojson',
        delivery_mode: 'hosted',
        url: 'https://maps-delivery-production.up.railway.app/v1/maps/editions/local.pier/2026-12-16.1/pier.geojson',
        sha256: 'b'.repeat(64),
        size_bytes: 2048,
        rights: { access: 'public', redistribution: 'permitted', attribution: 'Town of Provincetown' },
      },
      {
        id: 'local.address-index',
        edition: '2026-12-16.1',
        kind: 'geojson',
        format: 'geojson',
        encoding: 'json',
        delivery_mode: 'hosted',
        url: 'https://maps-delivery-production.up.railway.app/v1/maps/editions/local.address-index/2026-12-16.1/address-lookup.json',
        sha256: 'c'.repeat(64),
        size_bytes: 4096,
        rights: { access: 'public', redistribution: 'permitted', attribution: 'MassGIS' },
      },
      {
        id: 'terrain.topobathy-terrarium',
        edition: '2026-12-16.1',
        kind: 'raster',
        format: 'terrarium',
        encoding: 'terrarium',
        delivery_mode: 'hosted',
        url: 'https://maps-delivery-production.up.railway.app/v1/maps/editions/terrain.topobathy-terrarium/2026-12-16.1/topobathy-terrarium.pmtiles',
        sha256: 'd'.repeat(64),
        size_bytes: 8192,
        minzoom: 10,
        maxzoom: 14,
        rights: { access: 'public', redistribution: 'permitted', attribution: 'USGS / NOAA' },
      },
      {
        id: 'imagery.aerial-massgis-2023',
        edition: '2026-12-16.1',
        kind: 'raster',
        format: 'xyz',
        tile_scheme: 'wmts_zyx',
        tile_size: 256,
        delivery_mode: 'direct',
        url: 'https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/orthos2023/MapServer/tile/{z}/{y}/{x}',
        bounds: [-70.2585, 42.023, -70.1393, 42.0902],
        minzoom: 14,
        maxzoom: 18,
        rights: { access: 'public', redistribution: 'prohibited', attribution: 'MassGIS 2023' },
      },
    ],
  };
}

test('resolver.mjs browser mirror is byte-for-byte identical', () => {
  const src = fs.readFileSync(path.join(REPO_ROOT, 'maps/client/resolver.mjs'));
  const mirror = fs.readFileSync(path.join(REPO_ROOT, 'browser/maps/resolver.mjs'));
  assert.deepEqual(src, mirror);
});

test('resolves PMTiles, GeoJSON, Terrarium, direct XYZ, and flags local.address-index safely', () => {
  const resolver = createCatalogResolver(makeFixtureManifest());
  assert.ok(resolver instanceof CatalogResolver);

  const sources = resolver.resolveAllSources();
  assert.equal(sources['basemap.global'].type, 'vector');
  assert.ok(sources['basemap.global'].url.startsWith('pmtiles://https://'));
  assert.equal(sources['local.pier'].type, 'geojson');
  assert.equal(sources['terrain.topobathy-terrarium'].type, 'raster-dem');
  assert.equal(sources['terrain.topobathy-terrarium'].encoding, 'terrarium');
  assert.ok(sources['terrain.topobathy-terrarium'].url.startsWith('pmtiles://'));
  assert.equal(sources['imagery.aerial-massgis-2023'].type, 'raster');
  assert.ok(sources['imagery.aerial-massgis-2023'].tiles[0].includes('{z}/{y}/{x}'));

  // local.address-index must not be returned as a raw MapLibre geojson source
  assert.equal(sources['local.address-index'].type, 'data-index');
  assert.equal(sources['local.address-index'].mapLibreCompatible, false);
  const mlOnly = resolver.resolveAllSources({ mapLibreOnly: true });
  assert.equal('local.address-index' in mlOnly, false);
  assert.equal('local.pier' in mlOnly, true);

  assert.throws(() => resolver.resolveSource('missing.asset.id'), CatalogAssetNotFoundError);
});

test('rejects unsupported schema_version values strictly', () => {
  for (const badVersion of [0, 2, '1', null, undefined, true]) {
    const m = makeFixtureManifest();
    m.schema_version = badVersion;
    assert.throws(() => parseManifest(m), CatalogSchemaVersionError);
    assert.throws(() => validateManifest(m), CatalogSchemaVersionError);
    assert.throws(() => createCatalogResolver(m), CatalogSchemaVersionError);
  }
});

test('rejects non-public rights, prohibited hosted delivery, traversal, restricted zones, and disallowed hosts', () => {
  const mNonPublic = makeFixtureManifest();
  mNonPublic.assets[0].rights.access = 'restricted';
  assert.throws(() => validateManifest(mNonPublic), CatalogRightsError);

  const mProhibitedHosted = makeFixtureManifest();
  mProhibitedHosted.assets[4].delivery_mode = 'hosted';
  mProhibitedHosted.assets[4].sha256 = 'e'.repeat(64);
  mProhibitedHosted.assets[4].size_bytes = 512;
  assert.throws(() => validateManifest(mProhibitedHosted), CatalogRightsError);

  const mMissingSha = makeFixtureManifest();
  delete mMissingSha.assets[0].sha256;
  assert.throws(() => validateManifest(mMissingSha), CatalogManifestError);

  const mTraversal = makeFixtureManifest();
  mTraversal.assets[0].url = 'https://maps-delivery-production.up.railway.app/v1/maps/editions/../restricted/raw.pmtiles';
  assert.throws(() => validateManifest(mTraversal), CatalogRightsError);

  const mCandidateZone = makeFixtureManifest();
  mCandidateZone.assets[0].url = 'https://maps-delivery-production.up.railway.app/v1/maps/map-candidates/draft.pmtiles';
  assert.throws(() => validateManifest(mCandidateZone), CatalogRightsError);

  const mDisallowed = makeFixtureManifest();
  mDisallowed.assets[0].url = 'https://api.' + 'pier' + 'keeper.provincetown-ma.gov/tiles/x.pmtiles';
  assert.throws(() => validateManifest(mDisallowed), CatalogRightsError);
});

test('loadManifest follows Railway current.json pointer (manifest_key) and supports in-memory objects', async () => {
  const manifest = makeFixtureManifest();
  const pointer = {
    schema_version: 1,
    edition: '2026-12-16.5',
    manifest_key: 'manifests/2026-12-16.5/manifest.json',
  };
  const requested = [];
  const fakeFetch = async (url) => {
    requested.push(url);
    if (url.endsWith('/manifests/current.json')) {
      return { ok: true, status: 200, text: async () => JSON.stringify(pointer) };
    }
    if (url.endsWith('/v1/maps/manifests/2026-12-16.5/manifest.json')) {
      return { ok: true, status: 200, text: async () => JSON.stringify(manifest) };
    }
    return { ok: false, status: 404, text: async () => 'Not Found' };
  };

  const loaded = await loadManifest(
    'https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json',
    { fetchFn: fakeFetch, pinnedEdition: '2026-12-16.5' },
  );
  assert.equal(loaded.edition, '2026-12-16.5');
  assert.equal(requested.length, 2);
  assert.equal(requested[1], 'https://maps-delivery-production.up.railway.app/v1/maps/manifests/2026-12-16.5/manifest.json');

  // In-memory object call
  const direct = await loadManifest(manifest);
  assert.equal(direct.manifest.edition, '2026-12-16.5');

  // HTTP 500 throws CatalogNetworkError
  await assert.rejects(
    () =>
      loadManifest('https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json', {
        fetchFn: async () => ({ ok: false, status: 500, text: async () => 'Error' }),
      }),
    CatalogNetworkError,
  );
});

test('LayerManager mounts, toggles, updates opacity, unmounts cleanly, and replays after style reload', () => {
  const sources = new Map();
  const layers = new Map();
  const layout = new Map();
  const paint = new Map();
  const map = {
    getSource: (id) => sources.get(id),
    addSource: (id, def) => {
      if (sources.has(id)) throw new Error('duplicate source ' + id);
      sources.set(id, def);
    },
    removeSource: (id) => sources.delete(id),
    getLayer: (id) => layers.get(id),
    addLayer: (def) => {
      if (layers.has(def.id)) throw new Error('duplicate layer ' + def.id);
      layers.set(def.id, def);
    },
    removeLayer: (id) => layers.delete(id),
    setLayoutProperty: (id, k, v) => layout.set(`${id}:${k}`, v),
    setPaintProperty: (id, k, v) => paint.set(`${id}:${k}`, v),
    setFilter: (id, f) => paint.set(`${id}:filter`, f),
  };

  const mgr = createLayerManager(map);
  const spec = {
    id: 'buildings-overlay',
    sourceId: 'buildings-src',
    source: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
    layer: { id: 'buildings-overlay', type: 'fill', source: 'buildings-src', paint: { 'fill-opacity': 0.5 } },
  };
  mgr.mount(spec);
  assert.equal(layers.has('buildings-overlay'), true);
  assert.equal(sources.has('buildings-src'), true);

  mgr.setVisibility('buildings-overlay', false);
  assert.equal(layout.get('buildings-overlay:visibility'), 'none');

  mgr.setOpacity('buildings-overlay', 0.75);
  assert.equal(paint.get('buildings-overlay:fill-opacity'), 0.75);

  mgr.unmount('buildings-overlay');
  assert.equal(layers.has('buildings-overlay'), false);
  assert.equal(sources.has('buildings-src'), false);

  // Clean re-mount after unmount with zero collision
  mgr.mount(spec);
  assert.equal(layers.has('buildings-overlay'), true);

  // Simulate MapLibre setStyle clearing map state, then reapplyAll()
  sources.clear();
  layers.clear();
  mgr.reapplyAll();
  assert.equal(layers.has('buildings-overlay'), true);
  assert.equal(sources.has('buildings-src'), true);
});

test('createFeatureSelector tracks stable IDs, notifies subscribers, and clears cleanly', () => {
  const seen = [];
  const sel = createFeatureSelector({ onChange: (f) => seen.push(f) });
  sel.select({ id: '308638_867600', layer: 'buildings', properties: { struct_id: '308638_867600' } });
  assert.equal(sel.getSelected().id, '308638_867600');
  assert.equal(sel.selected.id, '308638_867600');
  sel.clear();
  assert.equal(sel.getSelected(), null);
  assert.equal(seen.length, 2);
});

test('registerPmtilesProtocol is idempotent per maplibregl instance', () => {
  let addCount = 0;
  const fakeMapLibre = {
    addProtocol: () => {
      addCount += 1;
    },
  };
  const fakePmtiles = {
    Protocol: class {
      constructor() {
        this.tile = () => {};
      }
    },
  };
  const r1 = registerPmtilesProtocol(fakeMapLibre, fakePmtiles);
  const r2 = registerPmtilesProtocol(fakeMapLibre, fakePmtiles);
  assert.equal(r1.registered, true);
  assert.equal(r1, r2);
  assert.equal(addCount, 1);
});

test('validateAssetUrl blocks SSRF metadata/private/IPv6/mapped hosts, credentials, bucket hostnames, control chars, and nested encoding', () => {
  const lh = 'local' + 'host';
  const lb4 = '127' + '.0.0.1';
  const blockedAlways = [
    'https://169.254.169.254/latest/meta-data',
    'https://0.0.0.0/v1/a.pmtiles',
    'https://100.64.0.1/v1/a.pmtiles',
    'https://10.0.0.1/v1/a.pmtiles',
    'https://172.16.0.1/v1/a.pmtiles',
    'https://192.168.1.1/v1/a.pmtiles',
    'https://svc.local/v1/a.pmtiles',
    'https://svc.internal/v1/a.pmtiles',
    'https://router.lan/v1/a.pmtiles',
    'https://[::]/v1/a.pmtiles',
    'https://[fe80::1]/v1/a.pmtiles',
    'https://[fc00::1]/v1/a.pmtiles',
    'https://[fd12::1]/v1/a.pmtiles',
    'https://[::ffff:169.254.169.254]/latest/meta-data',
    'https://[::ffff:a9fe:a9fe]/latest/meta-data',
    'https://[::ffff:' + lb4 + ']/v1/a.pmtiles',
    'https://[::ffff:7f00:1]/v1/a.pmtiles',
    'https://map-candidates.example.com/v1/a.pmtiles',
    'https://map-restricted.example.com/v1/a.pmtiles',
    'https://restricted.example.com/v1/a.pmtiles',
    'https://candidate.example.com/v1/a.pmtiles',
    'https://u' + ':p@maps-delivery-production.up.railway.app/v1/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/a.pmtiles\nX-Inject: 1',
    ' https://maps-delivery-production.up.railway.app/v1/a.pmtiles ',
    'https://maps-delivery-production.up.railway.app/v1/%252e%252e/secret/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/%256d%2561%2570-restricted/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/%2e%2e/secret/a.pmtiles',
  ];
  for (const url of blockedAlways) {
    assert.throws(() => validateAssetUrl(url, { allowLoopbackHttp: false }), CatalogError, `Must block: ${url}`);
    assert.throws(() => validateAssetUrl(url, { allowLoopbackHttp: true }), CatalogError, `Must block even with loopback: ${url}`);
  }

  // Loopback hosts must be rejected on both http: and https: when allowLoopbackHttp: false
  for (const lbUrl of [
    'https://' + lh + '/v1/a.pmtiles',
    'https://' + lb4 + '/v1/a.pmtiles',
    'https://127.0.0.2/v1/a.pmtiles',
    'https://[::1]/v1/a.pmtiles',
    'http://' + lh + ':8080/v1/a.pmtiles',
    'http://' + lb4 + ':8080/v1/a.pmtiles',
  ]) {
    assert.throws(() => validateAssetUrl(lbUrl, { allowLoopbackHttp: false }), CatalogRightsError, `Must block loopback: ${lbUrl}`);
    assert.doesNotThrow(() => validateAssetUrl(lbUrl, { allowLoopbackHttp: true }));
  }
});

test('loadManifest blocks pointer traversal, cross-origin escape, pointer loops, and wraps malformed URLs as CatalogError', async () => {
  const ptrUrl = 'https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json';

  // Untyped TypeError guard on malformed initial URL and relative traversal
  await assert.rejects(() => loadManifest('http://[bad', { fetchFn: async () => ({ ok: true }) }), CatalogManifestError);
  await assert.rejects(
    () => loadManifest('../etc/passwd', { baseUrl: ptrUrl, fetchFn: async () => ({ ok: true }) }),
    CatalogRightsError,
  );

  const hostilePointers = [
    { schema_version: 1, manifest_key: '../../etc/passwd' },
    { schema_version: 1, manifest_key: '/v1/maps/../../secret/x.json' },
    { schema_version: 1, manifest_key: '%2e%2e/%2e%2e/etc/passwd' },
    { schema_version: 1, manifest_key: '%252e%252e/%252e%252e/etc/passwd' },
    { schema_version: 1, manifest_key: '//evil.example/m.json' },
    { schema_version: 1, manifest_key: 'https://evil.example/m.json' },
    { schema_version: 1, manifest_path: '//evil.example/m.json' },
    { schema_version: 1, manifest_path: 'https://evil.example/m.json' },
    { schema_version: 1, manifest_url: 'https://evil.example/m.json' },
    { schema_version: 1, manifest_url: 'https://maps-delivery-production.up.railway.app@evil.example/m.json' },
    { schema_version: 1, manifest_url: 'http://[bad' },
    { schema_version: 1, manifest_key: ' manifests/2026-12-16.5/manifest.json ' },
    { schema_version: 1, manifest_key: 'manifests/2026-12-16.5/manifest.json\n' },
  ];

  for (const ptr of hostilePointers) {
    let fetchCount = 0;
    const fakeFetch = async () => {
      fetchCount += 1;
      return { ok: true, status: 200, text: async () => JSON.stringify(ptr) };
    };
    await assert.rejects(() => loadManifest(ptrUrl, { fetchFn: fakeFetch }), CatalogError);
    assert.equal(fetchCount, 1, `Hostile pointer must not perform follow-up fetch: ${JSON.stringify(ptr)}`);
  }

  // Fast-fail pointer redirect loops A -> A (1 fetch) and A -> B -> A (2 fetches)
  let selfCount = 0;
  await assert.rejects(
    () =>
      loadManifest(ptrUrl, {
        fetchFn: async () => {
          selfCount += 1;
          return {
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ schema_version: 1, manifest_path: '/v1/maps/manifests/current.json' }),
          };
        },
      }),
    CatalogManifestError,
  );
  assert.equal(selfCount, 1);

  let cycleCount = 0;
  await assert.rejects(
    () =>
      loadManifest(ptrUrl, {
        fetchFn: async (u) => {
          cycleCount += 1;
          const next = u.endsWith('current.json') ? '/v1/maps/manifests/b.json' : '/v1/maps/manifests/current.json';
          return { ok: true, status: 200, text: async () => JSON.stringify({ schema_version: 1, manifest_path: next }) };
        },
      }),
    CatalogManifestError,
  );
  assert.equal(cycleCount, 2);
});

test('validateManifest enforces lowercase sha256, trimmed asset.id, and valid asset.kind', () => {
  const mUpper = makeFixtureManifest();
  mUpper.assets[0].sha256 = 'A'.repeat(64);
  assert.throws(() => validateManifest(mUpper), CatalogManifestError);

  const mPadded = makeFixtureManifest();
  mPadded.assets[0].id = ' basemap.global ';
  assert.throws(() => validateManifest(mPadded), CatalogManifestError);

  const mBogusKind = makeFixtureManifest();
  mBogusKind.assets[0].kind = 'bogus';
  assert.throws(() => validateManifest(mBogusKind), CatalogManifestError);
});

test('LayerManager handles shared sources, refuses unmanaged unmount, maps hillshade opacity, and FeatureSelector snapshots listeners', () => {
  const sources = new Map([['base-src', { type: 'vector' }]]);
  const layers = new Map([['basemap-water', { id: 'basemap-water', type: 'fill', source: 'base-src' }]]);
  const paint = new Map();
  const map = {
    getSource: (id) => sources.get(id),
    addSource: (id, def) => sources.set(id, def),
    removeSource: (id) => sources.delete(id),
    getLayer: (id) => layers.get(id),
    addLayer: (def) => {
      if (def.source && !sources.has(def.source)) throw new Error(`Missing source ${def.source} for layer ${def.id}`);
      layers.set(def.id, def);
    },
    removeLayer: (id) => layers.delete(id),
    setLayoutProperty: () => {},
    setPaintProperty: (id, k, v) => {
      const layer = layers.get(id);
      if (layer?.type === 'hillshade' && k === 'fill-opacity') {
        throw new Error('Invalid paint property "fill-opacity" for layer type "hillshade"');
      }
      paint.set(`${id}:${k}`, v);
    },
    setFilter: () => {},
  };

  const mgr = createLayerManager(map);
  // Refuse removing unmanaged basemap layer
  assert.equal(mgr.unmount('basemap-water'), false);
  assert.equal(layers.has('basemap-water'), true);

  // Shared-source lifecycle: mount A (defines source) & B (shares source), unmount A, reapplyAll, unmount B
  mgr.mount({
    id: 'shared-A',
    sourceId: 'shared-src',
    source: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
    layer: { id: 'shared-A', type: 'fill', source: 'shared-src' },
  });
  mgr.mount({
    id: 'shared-B',
    sourceId: 'shared-src',
    layer: { id: 'shared-B', type: 'line', source: 'shared-src' },
  });
  assert.equal(mgr.unmount('shared-A'), true);
  assert.equal(sources.has('shared-src'), true);

  // Style reload clears map; reapplyAll must recreate shared-src before shared-B
  sources.clear();
  layers.clear();
  assert.doesNotThrow(() => mgr.reapplyAll());
  assert.equal(sources.has('shared-src'), true);
  assert.equal(layers.has('shared-B'), true);

  // Unmounting last consumer removes shared-src cleanly
  assert.equal(mgr.unmount('shared-B'), true);
  assert.equal(sources.has('shared-src'), false);

  // hillshade setOpacity maps to hillshade-exaggeration (never fill-opacity)
  mgr.mount({
    id: 'l-hillshade',
    sourceId: 'dem-src',
    source: { type: 'raster-dem', tiles: ['https://example.com/{z}/{x}/{y}.png'] },
    layer: { id: 'l-hillshade', type: 'hillshade', source: 'dem-src' },
  });
  assert.doesNotThrow(() => mgr.setOpacity('l-hillshade', 0.45));
  assert.equal(paint.get('l-hillshade:hillshade-exaggeration'), 0.45);
  assert.equal(paint.has('l-hillshade:fill-opacity'), false);

  // FeatureSelector snapshot iteration prevents infinite loop on self-resubscribe
  const sel = createFeatureSelector();
  let calls = 0;
  let unsub = () => {};
  const cb = () => {
    calls += 1;
    unsub();
    unsub = sel.onSelect(cb);
  };
  unsub = sel.onSelect(cb);
  sel.select({ id: 'feat-1', properties: {} });
  assert.equal(calls, 1);
});

test('W2-B1 & W2-OBS-1: blocks backslash-only traversal, scheme-without-//, triple-slash/single-label, %3F/%23 zone truncation, 6to4/doc IPv6, manifest_key query/hash, fragment loops, and HTTP 302 redirects', async () => {
  const freshBlocked = [
    'https://maps-delivery-production.up.railway.app\\v1\\maps\\..\\secret\\a.pmtiles',
    'https://maps-delivery-production.up.railway.app\\..\\etc\\passwd',
    'https:maps-delivery-production.up.railway.app\\v1\\..\\secret\\a.pmtiles',
    'https:maps-delivery-production.up.railway.app/v1/a.pmtiles',
    'https:///v1/a.pmtiles',
    'https:///maps-delivery-production.up.railway.app/v1/a.pmtiles',
    'https://intranet/v1/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/%3F/%6d%61%70-restricted/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/%23/%6d%61%70-restricted/a.pmtiles',
    'https://maps-delivery-production.up.railway.app/v1/%253F/%256d%2561%2570-candidates/a.pmtiles',
    'https://[2002:a9fe:a9fe::1]/latest/meta-data',
    'https://[2002:7f00:1::1]/v1/a.pmtiles',
    'https://[2001:db8::1]/v1/a.pmtiles',
  ];
  for (const badUrl of freshBlocked) {
    assert.throws(() => validateAssetUrl(badUrl, { allowLoopbackHttp: false }), CatalogError, `Must block: ${badUrl}`);
    assert.throws(() => validateAssetUrl(badUrl, { allowLoopbackHttp: true }), CatalogError, `Must block with loopback: ${badUrl}`);

    const m = makeFixtureManifest();
    m.assets[0].url = badUrl;
    assert.throws(() => validateManifest(m), CatalogError, `validateManifest must block: ${badUrl}`);
  }

  // Literal query string on valid public asset URL remains allowed
  assert.doesNotThrow(() =>
    validateAssetUrl('https://maps-delivery-production.up.railway.app/v1/maps/a.pmtiles?v=2&tag=candidates'),
  );

  // loadManifest initial URL & pointer encoded %3F/%23 and manifest_key ?/# rejection
  const ptrUrl = 'https://maps-delivery-production.up.railway.app/v1/maps/manifests/current.json';
  let initFetchCount = 0;
  await assert.rejects(
    () =>
      loadManifest('https://maps-delivery-production.up.railway.app/v1/%3F/%6d%61%70-restricted/current.json', {
        fetchFn: async () => {
          initFetchCount += 1;
          return { ok: true, status: 200, text: async () => JSON.stringify(makeFixtureManifest()) };
        },
      }),
    CatalogRightsError,
  );
  assert.equal(initFetchCount, 0);

  const freshHostilePointers = [
    { schema_version: 1, manifest_key: '/v1/%3F/%6d%61%70-restricted/m.json' },
    { schema_version: 1, manifest_key: 'manifests/2026-12-16.5/manifest.json?evil=1' },
    { schema_version: 1, manifest_key: 'manifests/2026-12-16.5/manifest.json#hop1' },
    { schema_version: 1, manifest_key: 'manifests/2026-12-16.5/manifest.json%3Fevil=1' },
    { schema_version: 1, manifest_url: 'https:maps-delivery-production.up.railway.app/v1/maps/m.json' },
    { schema_version: 1, manifest_url: 'https:///maps-delivery-production.up.railway.app/v1/maps/m.json' },
  ];
  for (const ptr of freshHostilePointers) {
    let fetches = 0;
    await assert.rejects(
      () =>
        loadManifest(ptrUrl, {
          fetchFn: async () => {
            fetches += 1;
            return { ok: true, status: 200, text: async () => JSON.stringify(ptr) };
          },
        }),
      CatalogError,
    );
    assert.equal(fetches, 1, `Pointer must not follow up: ${JSON.stringify(ptr)}`);
  }

  // Fragment-differentiated self-loop fast-fails in 1 fetch
  let fragCount = 0;
  await assert.rejects(
    () =>
      loadManifest(ptrUrl, {
        fetchFn: async () => {
          fragCount += 1;
          return {
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ schema_version: 1, manifest_path: '/v1/maps/manifests/current.json#hop1' }),
          };
        },
      }),
    CatalogManifestError,
  );
  assert.equal(fragCount, 1);

  // HTTP 302 response.url redirects: cross-origin, metadata, and restricted zone all blocked
  const manifestJson = JSON.stringify(makeFixtureManifest());
  for (const badRedirect of [
    'https://evil.example/evil-manifest.json',
    'http://169.254.169.254/latest/meta-data',
    'https://maps-delivery-production.up.railway.app/v1/map-restricted/m.json',
    'https://maps-delivery-production.up.railway.app/v1/%3F/%6d%61%70-restricted/m.json',
  ]) {
    await assert.rejects(
      () =>
        loadManifest(ptrUrl, {
          fetchFn: async () => ({
            ok: true,
            status: 200,
            url: badRedirect,
            text: async () => manifestJson,
          }),
        }),
      CatalogRightsError,
      `HTTP 302 redirect must be blocked: ${badRedirect}`,
    );
  }

  // Legitimate same-origin HTTP 302 updates returned url & subsequent pointer base
  const redirectedTarget = 'https://maps-delivery-production.up.railway.app/v1/maps/manifests/2026-12-16.5/manifest.json';
  const okRedirect = await loadManifest(ptrUrl, {
    fetchFn: async () => ({
      ok: true,
      status: 200,
      url: redirectedTarget,
      text: async () => manifestJson,
    }),
  });
  assert.equal(okRedirect.url, redirectedTarget);
});

test('W2-B4 & W2-OBS-4: LayerManager.update({ filter: null }) omits filter on reapplyAll() and setOpacity ignores non-numbers', () => {
  const sources = new Map();
  const layers = new Map();
  const filters = new Map();
  const paint = new Map();

  const map = {
    getSource: (id) => sources.get(id),
    addSource: (id, def) => sources.set(id, def),
    removeSource: (id) => sources.delete(id),
    getLayer: (id) => layers.get(id),
    addLayer: (def) => {
      if ('filter' in def && !Array.isArray(def.filter)) {
        throw new Error(`MapLibre Style Spec error: layers.${def.id}.filter expected array, got ${def.filter}`);
      }
      layers.set(def.id, def);
    },
    removeLayer: (id) => layers.delete(id),
    setLayoutProperty: () => {},
    setPaintProperty: (id, k, v) => paint.set(`${id}:${k}`, v),
    setFilter: (id, f) => filters.set(id, f),
  };

  const mgr = createLayerManager(map);
  mgr.mount({
    id: 'filtered-layer',
    sourceId: 'src-1',
    source: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } },
    layer: {
      id: 'filtered-layer',
      type: 'fill',
      source: 'src-1',
      filter: ['==', ['get', 'kind'], 'pier'],
      paint: { 'fill-opacity': 0.6 },
    },
  });

  mgr.update('filtered-layer', { filter: null });
  assert.equal(filters.get('filtered-layer'), null);
  assert.equal('filter' in mgr.getLayerSpec('filtered-layer').layer, false);

  // Simulate style switch + reapplyAll(): must NOT pass filter: null into map.addLayer()
  sources.clear();
  layers.clear();
  assert.doesNotThrow(() => mgr.reapplyAll());
  assert.equal('filter' in layers.get('filtered-layer'), false);

  // setOpacity rejects null, whitespace string, boolean, array, NaN, Infinity
  mgr.setOpacity('filtered-layer', 0.6);
  for (const badAlpha of [null, undefined, '   ', '', '0.5', false, true, [], {}, Number.NaN, Number.POSITIVE_INFINITY]) {
    mgr.setOpacity('filtered-layer', badAlpha);
  }
  assert.equal(paint.get('filtered-layer:fill-opacity'), 0.6);
  assert.equal(mgr.getLayerSpec('filtered-layer').layer.paint['fill-opacity'], 0.6);
});


