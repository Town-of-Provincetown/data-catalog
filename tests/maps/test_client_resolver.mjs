import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  CatalogAssetNotFoundError,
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
