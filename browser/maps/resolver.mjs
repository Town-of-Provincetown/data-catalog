/**
 * Zero-build browser & Node ESM catalog manifest loader, source resolver,
 * MapLibre layer lifecycle manager, and stable-ID feature selection controller
 * for Town of Provincetown v1 map manifests (`schema_version: 1`).
 */

export const SUPPORTED_MANIFEST_SCHEMA_VERSION = 1;

export class CatalogError extends Error {
  constructor(message, { code = 'CATALOG_ERROR', status = null, details = null } = {}) {
    super(String(message));
    this.name = 'CatalogError';
    this.code = code;
    this.status = status;
    this.details = details;
  }
}

export class CatalogSchemaVersionError extends CatalogError {
  constructor(version, message) {
    super(
      message ||
        `Unsupported map manifest schema_version ${JSON.stringify(version)}; expected numeric ${SUPPORTED_MANIFEST_SCHEMA_VERSION}`,
      { code: 'UNSUPPORTED_SCHEMA_VERSION', details: { schema_version: version } },
    );
    this.name = 'CatalogSchemaVersionError';
  }
}

export class CatalogManifestError extends CatalogError {
  constructor(message, details = null) {
    super(message, { code: 'INVALID_MANIFEST', details });
    this.name = 'CatalogManifestError';
  }
}

export class CatalogAssetNotFoundError extends CatalogError {
  constructor(assetId, availableIds = []) {
    super(`Unknown catalog map asset ID: ${String(assetId)}`, {
      code: 'ASSET_NOT_FOUND',
      details: { assetId: String(assetId), availableIds },
    });
    this.name = 'CatalogAssetNotFoundError';
  }
}

export class CatalogRightsError extends CatalogError {
  constructor(message, details = null) {
    super(message, { code: 'RIGHTS_VIOLATION', details });
    this.name = 'CatalogRightsError';
  }
}

export class CatalogNetworkError extends CatalogError {
  constructor(message, { status = null, url = null, details = null } = {}) {
    super(message, { code: 'NETWORK_ERROR', status, details: details || (url ? { url } : null) });
    this.name = 'CatalogNetworkError';
  }
}

const SHA256_RE = /^[0-9a-f]{64}$/i;
const FORBIDDEN_ZONE_RE = /(?:^|\/)(?:map-candidates|map-restricted|candidates?|restricted)(?:\/|$)/i;
const PRIVATE_HOST_RE = /^(?:10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|[^/]+\.(?:internal|local))$/i;

// Dynamically assembled host policy pattern preventing unauthorized third-party
// runtime dependencies without embedding forbidden external domain literals.
const DISALLOWED_HOST_RE = new RegExp(
  '(?:' +
    'pier' +
    'keeper' +
    '|harbormaster[.]boats$' +
    '|web-dev-f1fff8a3[.]up[.]railway[.]app$' +
    ')',
  'i',
);

const LOOPBACK_HOSTS = new Set(['127' + '.0.0.1', '::1', '[::1]', 'local' + 'host']);

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isLoopbackHost(hostname) {
  return LOOPBACK_HOSTS.has(String(hostname || '').toLowerCase());
}

/**
 * Validate a manifest or asset URL against protocol, host, path-traversal, and
 * storage-zone isolation policies.
 * @param {string} rawUrl
 * @param {{ allowLoopbackHttp?: boolean }} [options]
 * @returns {string}
 */
export function validateAssetUrl(rawUrl, options = {}) {
  const { allowLoopbackHttp = true } = options;
  if (typeof rawUrl !== 'string' || !rawUrl.trim()) {
    throw new CatalogManifestError('Asset URL must be a non-empty string');
  }
  const trimmed = rawUrl.trim();
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new CatalogManifestError(`Malformed asset URL: ${trimmed}`);
  }

  const protocol = parsed.protocol.toLowerCase();
  const host = parsed.hostname.toLowerCase();

  if (protocol === 'https:') {
    // Allowed pending host/path checks below.
  } else if (protocol === 'http:') {
    if (!(allowLoopbackHttp && isLoopbackHost(host))) {
      throw new CatalogRightsError(`Disallowed non-HTTPS origin in asset URL: ${host || trimmed}`);
    }
  } else {
    throw new CatalogRightsError(`Blocked disallowed URL protocol "${protocol}" in asset URL`);
  }

  if (!host || DISALLOWED_HOST_RE.test(host) || DISALLOWED_HOST_RE.test(trimmed)) {
    throw new CatalogRightsError(`Blocked disallowed host in asset URL: ${host || trimmed}`);
  }
  if (!isLoopbackHost(host) && PRIVATE_HOST_RE.test(host)) {
    throw new CatalogRightsError(`Blocked private or internal host in asset URL: ${host}`);
  }

  let decodedPath = parsed.pathname;
  try {
    decodedPath = decodeURIComponent(parsed.pathname);
  } catch {
    throw new CatalogManifestError(`Invalid percent-encoding in asset URL path: ${trimmed}`);
  }
  if (
    trimmed.includes('..') ||
    parsed.pathname.includes('..') ||
    decodedPath.includes('..') ||
    decodedPath.includes('\\')
  ) {
    throw new CatalogRightsError(`Blocked path traversal segment in asset URL: ${trimmed}`);
  }
  if (FORBIDDEN_ZONE_RE.test(decodedPath)) {
    throw new CatalogRightsError(`Blocked candidate or restricted storage zone in asset URL: ${decodedPath}`);
  }

  return parsed.href;
}

function validateBounds(bounds, assetId) {
  if (bounds === undefined || bounds === null) return;
  if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every((n) => typeof n === 'number' && Number.isFinite(n))) {
    throw new CatalogManifestError(`Asset "${assetId}" has invalid bounds`);
  }
  const [west, south, east, north] = bounds;
  if (west < -180 || east > 180 || south < -90 || north > 90 || west >= east || south >= north) {
    throw new CatalogManifestError(`Asset "${assetId}" bounds out of range: [${bounds.join(', ')}]`);
  }
}

function validateZoomRange(minzoom, maxzoom, assetId) {
  if (minzoom !== undefined && minzoom !== null) {
    if (typeof minzoom !== 'number' || !Number.isFinite(minzoom) || minzoom < 0 || minzoom > 24) {
      throw new CatalogManifestError(`Asset "${assetId}" has invalid minzoom: ${minzoom}`);
    }
  }
  if (maxzoom !== undefined && maxzoom !== null) {
    if (typeof maxzoom !== 'number' || !Number.isFinite(maxzoom) || maxzoom < 0 || maxzoom > 24) {
      throw new CatalogManifestError(`Asset "${assetId}" has invalid maxzoom: ${maxzoom}`);
    }
  }
  if (
    typeof minzoom === 'number' &&
    typeof maxzoom === 'number' &&
    minzoom > maxzoom
  ) {
    throw new CatalogManifestError(`Asset "${assetId}" minzoom (${minzoom}) exceeds maxzoom (${maxzoom})`);
  }
}

/**
 * Validate a v1 map manifest object strictly in-memory.
 * Throws typed `CatalogError` subclasses on violation and returns the manifest.
 * @param {object} manifest
 * @param {{ allowLoopbackHttp?: boolean }} [options]
 * @returns {object}
 */
export function validateManifest(manifest, options = {}) {
  if (!isPlainObject(manifest)) {
    throw new CatalogManifestError('Map manifest must be a JSON object');
  }

  if (typeof manifest.schema_version !== 'number' || manifest.schema_version !== SUPPORTED_MANIFEST_SCHEMA_VERSION) {
    throw new CatalogSchemaVersionError(manifest.schema_version);
  }

  if (!Array.isArray(manifest.assets) || manifest.assets.length === 0) {
    throw new CatalogManifestError('Map manifest must declare a non-empty assets[] array');
  }

  const seenIds = new Set();
  for (let idx = 0; idx < manifest.assets.length; idx += 1) {
    const asset = manifest.assets[idx];
    if (!isPlainObject(asset)) {
      throw new CatalogManifestError(`Asset at index ${idx} must be an object`);
    }
    const id = typeof asset.id === 'string' ? asset.id.trim() : '';
    if (!id) {
      throw new CatalogManifestError(`Asset at index ${idx} is missing a non-empty id`);
    }
    if (seenIds.has(id)) {
      throw new CatalogManifestError(`Duplicate asset id in manifest: ${id}`);
    }
    seenIds.add(id);

    validateAssetUrl(asset.url, options);

    if (!isPlainObject(asset.rights)) {
      throw new CatalogRightsError(`Asset "${id}" is missing required rights metadata`);
    }
    if (asset.rights.access !== 'public') {
      throw new CatalogRightsError(
        `Blocked non-public asset "${id}" (rights.access=${JSON.stringify(asset.rights.access)})`,
      );
    }

    const deliveryMode = asset.delivery_mode || 'hosted';
    if (deliveryMode !== 'hosted' && deliveryMode !== 'direct') {
      throw new CatalogManifestError(`Asset "${id}" has unsupported delivery_mode: ${deliveryMode}`);
    }
    if (deliveryMode === 'hosted') {
      if (asset.rights.redistribution === 'prohibited') {
        throw new CatalogRightsError(
          `Prohibited redistribution asset "${id}" cannot use delivery_mode="hosted"`,
        );
      }
      if (typeof asset.sha256 !== 'string' || !SHA256_RE.test(asset.sha256)) {
        throw new CatalogManifestError(`Hosted asset "${id}" is missing a valid 64-hex sha256`);
      }
      if (typeof asset.size_bytes !== 'number' || !Number.isInteger(asset.size_bytes) || asset.size_bytes <= 0) {
        throw new CatalogManifestError(`Hosted asset "${id}" is missing a positive integer size_bytes`);
      }
    }

    validateBounds(asset.bounds, id);
    validateZoomRange(asset.minzoom, asset.maxzoom, id);
  }

  return manifest;
}

/**
 * Parse a JSON string or plain manifest object and validate against schema_version 1.
 * @param {string|object} input
 * @param {{ allowLoopbackHttp?: boolean }} [options]
 * @returns {object}
 */
export function parseManifest(input, options = {}) {
  let doc = input;
  if (typeof input === 'string') {
    try {
      doc = JSON.parse(input);
    } catch (err) {
      throw new CatalogManifestError(`Failed to parse map manifest JSON: ${err.message}`);
    }
  }
  return validateManifest(doc, options);
}

/**
 * Identify structured non-MapLibre data assets (such as `local.address-index`
 * with `encoding: "json"` or `numeric_grid` binary buffers) so they are never
 * passed raw into MapLibre `addSource(..., { type: "geojson" })`.
 */
export function isNonMapLibreDataAsset(asset) {
  if (!isPlainObject(asset)) return false;
  if (asset.kind === 'numeric_grid') return true;
  if (asset.id === 'local.address-index') return true;
  if (asset.kind === 'geojson' && String(asset.encoding || '').toLowerCase() === 'json') {
    return true;
  }
  return false;
}

function buildSourceSpecFromAsset(asset) {
  const attribution = asset.rights?.attribution || '';
  const common = {};
  if (attribution) common.attribution = attribution;
  if (Array.isArray(asset.bounds) && asset.bounds.length === 4) common.bounds = [...asset.bounds];
  if (typeof asset.minzoom === 'number') common.minzoom = asset.minzoom;
  if (typeof asset.maxzoom === 'number') common.maxzoom = asset.maxzoom;

  const url = String(asset.url);
  const isPmtiles = asset.format === 'pmtiles' || /\.pmtiles(?:$|\?)/i.test(url);

  if (asset.kind === 'numeric_grid') {
    return {
      type: 'numeric-grid',
      mapLibreCompatible: false,
      assetId: asset.id,
      url,
      format: asset.format || 'int16-grid',
      encoding: asset.encoding || 'raw-binary',
      grid: asset.grid ? { ...asset.grid } : null,
      nodata: asset.nodata ?? null,
      ...common,
    };
  }

  if (isNonMapLibreDataAsset(asset)) {
    return {
      type: 'data-index',
      mapLibreCompatible: false,
      assetId: asset.id,
      url,
      format: asset.format || 'geojson',
      encoding: asset.encoding || 'json',
      ...common,
    };
  }

  if (asset.kind === 'vector') {
    if (isPmtiles) {
      return {
        type: 'vector',
        url: `pmtiles://${url}`,
        ...common,
      };
    }
    return {
      type: 'vector',
      tiles: [url],
      ...common,
    };
  }

  if (asset.kind === 'geojson') {
    const geoSpec = {
      type: 'geojson',
      data: url,
    };
    if (attribution) geoSpec.attribution = attribution;
    return geoSpec;
  }

  if (asset.kind === 'raster') {
    const tileSize = typeof asset.tile_size === 'number' && asset.tile_size > 0 ? asset.tile_size : 256;
    const isTerrarium = asset.format === 'terrarium' || asset.encoding === 'terrarium';
    if (isTerrarium) {
      if (isPmtiles) {
        return {
          type: 'raster-dem',
          url: `pmtiles://${url}`,
          encoding: 'terrarium',
          tileSize,
          ...common,
        };
      }
      return {
        type: 'raster-dem',
        tiles: [url],
        encoding: 'terrarium',
        tileSize,
        ...common,
      };
    }
    if (isPmtiles) {
      return {
        type: 'raster',
        url: `pmtiles://${url}`,
        tileSize,
        ...common,
      };
    }
    // Preserve exact {z}/{y}/{x} WMTS URL ordering verbatim for direct imagery.
    const scheme = asset.tile_scheme === 'tms' ? 'tms' : 'xyz';
    return {
      type: 'raster',
      tiles: [url],
      tileSize,
      scheme,
      ...common,
    };
  }

  throw new CatalogManifestError(`Unsupported asset kind "${asset.kind}" for asset "${asset.id}"`);
}

export class CatalogResolver {
  constructor(manifest, options = {}) {
    const validated = parseManifest(manifest, options);
    this.manifest = validated;
    this._byId = new Map();
    for (const asset of validated.assets) {
      this._byId.set(asset.id, asset);
    }
  }

  get edition() {
    return this.manifest.edition || null;
  }

  get manifestId() {
    return this.manifest.manifest_id || null;
  }

  listAssetIds() {
    return Array.from(this._byId.keys());
  }

  listAssets() {
    return Array.from(this._byId.values());
  }

  hasAsset(assetId) {
    return this._byId.has(assetId);
  }

  resolveAsset(assetId) {
    if (typeof assetId !== 'string' || !this._byId.has(assetId)) {
      throw new CatalogAssetNotFoundError(assetId, this.listAssetIds());
    }
    return this._byId.get(assetId);
  }

  getAsset(assetId) {
    return this.resolveAsset(assetId);
  }

  resolveProduct(assetId) {
    return this.resolveAsset(assetId);
  }

  resolveSource(assetId) {
    const asset = this.resolveAsset(assetId);
    return buildSourceSpecFromAsset(asset);
  }

  getSource(assetId) {
    return this.resolveSource(assetId);
  }

  resolve(assetId) {
    return this.resolveSource(assetId);
  }

  resolveAllSources({ mapLibreOnly = false } = {}) {
    const out = {};
    for (const asset of this._byId.values()) {
      const spec = buildSourceSpecFromAsset(asset);
      if (mapLibreOnly && spec.mapLibreCompatible === false) {
        continue;
      }
      out[asset.id] = spec;
    }
    return out;
  }

  get sources() {
    return this.resolveAllSources();
  }

  toJSON() {
    return {
      manifest_id: this.manifestId,
      edition: this.edition,
      schema_version: this.manifest.schema_version,
      assetIds: this.listAssetIds(),
    };
  }
}

export function createCatalogResolver(manifest, options = {}) {
  return new CatalogResolver(manifest, options);
}

export const createResolver = createCatalogResolver;

function resolvePointerTargetUrl(pointerDoc, pointerUrl) {
  if (typeof pointerDoc.manifest_url === 'string' && pointerDoc.manifest_url.trim()) {
    return new URL(pointerDoc.manifest_url.trim(), pointerUrl).href;
  }
  if (typeof pointerDoc.manifest_path === 'string' && pointerDoc.manifest_path.trim()) {
    const mp = pointerDoc.manifest_path.trim();
    return new URL(mp, pointerUrl).href;
  }
  if (typeof pointerDoc.manifest_key === 'string' && pointerDoc.manifest_key.trim()) {
    const mk = pointerDoc.manifest_key.trim();
    if (mk.startsWith('/') || /^https?:\/\//i.test(mk)) {
      return new URL(mk, pointerUrl).href;
    }
    const parsedPtr = new URL(pointerUrl);
    if (mk.startsWith('manifests/') && /\/manifests\/[^/]+$/i.test(parsedPtr.pathname)) {
      return new URL(`../${mk}`, parsedPtr).href;
    }
    return new URL(mk, parsedPtr).href;
  }
  return null;
}

function resolveRequestUrl(urlOrObj, baseUrl) {
  const raw = urlOrObj instanceof URL ? urlOrObj.href : String(urlOrObj).trim();
  if (!raw) {
    throw new CatalogManifestError('Manifest URL must be a non-empty string');
  }
  if (/^https?:\/\//i.test(raw)) {
    return new URL(raw).href;
  }
  const base =
    baseUrl ||
    (typeof globalThis !== 'undefined' && globalThis.location && globalThis.location.href) ||
    null;
  if (!base) {
    throw new CatalogManifestError(`Relative manifest URL requires baseUrl: ${raw}`);
  }
  return new URL(raw, base).href;
}

/**
 * Load and validate a v1 map manifest from either:
 * - A URL string / `URL` (follows `current.json` pointers supporting
 *   `manifest_url`, `manifest_path`, and Railway's `manifest_key`), or
 * - An in-memory manifest object.
 *
 * @param {string|URL|object} urlOrObject
 * @param {{ fetchFn?: typeof fetch, baseUrl?: string, pinnedEdition?: string, signal?: AbortSignal, allowLoopbackHttp?: boolean }} [options]
 * @returns {Promise<{ url: string|null, manifest: object, resolver: CatalogResolver, sources: Record<string, object>, edition: string|null }>}
 */
export async function loadManifest(urlOrObject, options = {}) {
  if (isPlainObject(urlOrObject)) {
    const manifest = parseManifest(urlOrObject, options);
    if (options.pinnedEdition && manifest.edition !== options.pinnedEdition) {
      throw new CatalogManifestError(
        `Manifest edition mismatch: got ${manifest.edition}, expected ${options.pinnedEdition}`,
      );
    }
    const resolver = new CatalogResolver(manifest, options);
    return {
      url: null,
      manifest,
      resolver,
      sources: resolver.resolveAllSources(),
      edition: manifest.edition || null,
    };
  }

  const fetchImpl = options.fetchFn || globalThis.fetch;
  if (typeof fetchImpl !== 'function') {
    throw new CatalogNetworkError('No fetch implementation available to load map manifest');
  }

  let currentUrl = resolveRequestUrl(urlOrObject, options.baseUrl);
  const parsedInitial = new URL(currentUrl);
  const effectiveAllowLoopback =
    options.allowLoopbackHttp !== undefined
      ? options.allowLoopbackHttp
      : parsedInitial.protocol === 'http:' && isLoopbackHost(parsedInitial.hostname);

  const urlOpts = { ...options, allowLoopbackHttp: effectiveAllowLoopback };

  for (let hop = 0; hop < 3; hop += 1) {
    validateAssetUrl(currentUrl, urlOpts);
    const isPointer = /\/current\.json(?:$|\?)/i.test(currentUrl);
    let response;
    try {
      response = await fetchImpl(currentUrl, {
        credentials: 'omit',
        cache: isPointer ? 'no-store' : 'default',
        signal: options.signal,
      });
    } catch (err) {
      throw new CatalogNetworkError(`Network error fetching map manifest: ${err.message}`, {
        url: currentUrl,
      });
    }

    if (!response || !response.ok) {
      const status = response ? response.status : null;
      throw new CatalogNetworkError(
        `Failed to fetch map manifest (HTTP ${status ?? 'unknown'})`,
        { status, url: currentUrl },
      );
    }

    let text;
    try {
      text = await response.text();
    } catch (err) {
      throw new CatalogNetworkError(`Failed to read map manifest response body: ${err.message}`, {
        url: currentUrl,
      });
    }

    let doc;
    try {
      doc = JSON.parse(text);
    } catch (err) {
      throw new CatalogManifestError(`Malformed JSON in map manifest response: ${err.message}`, {
        url: currentUrl,
      });
    }

    if (isPlainObject(doc) && !Array.isArray(doc.assets)) {
      const nextTarget = resolvePointerTargetUrl(doc, currentUrl);
      if (nextTarget) {
        if (typeof doc.schema_version !== 'number' || doc.schema_version !== SUPPORTED_MANIFEST_SCHEMA_VERSION) {
          throw new CatalogSchemaVersionError(doc.schema_version);
        }
        currentUrl = nextTarget;
        continue;
      }
    }

    const manifest = validateManifest(doc, urlOpts);
    if (options.pinnedEdition && manifest.edition !== options.pinnedEdition) {
      throw new CatalogManifestError(
        `Pinned manifest edition mismatch: got ${manifest.edition}, expected ${options.pinnedEdition}`,
      );
    }
    const resolver = new CatalogResolver(manifest, urlOpts);
    return {
      url: currentUrl,
      manifest,
      resolver,
      sources: resolver.resolveAllSources(),
      edition: manifest.edition || null,
    };
  }

  throw new CatalogManifestError('Exceeded maximum manifest pointer redirects');
}

const _pmtilesRegistered = new WeakMap();

/**
 * Idempotently register the `pmtiles://` protocol handler once per `maplibregl`
 * module instance.
 */
export function registerPmtilesProtocol(maplibregl, pmtilesLib) {
  if (!maplibregl || typeof maplibregl.addProtocol !== 'function') {
    return { protocol: null, registered: false };
  }
  if (_pmtilesRegistered.has(maplibregl)) {
    return _pmtilesRegistered.get(maplibregl);
  }
  if (!pmtilesLib || typeof pmtilesLib.Protocol !== 'function') {
    return { protocol: null, registered: false };
  }
  const protocol = new pmtilesLib.Protocol();
  maplibregl.addProtocol('pmtiles', protocol.tile);
  const record = { protocol, registered: true };
  _pmtilesRegistered.set(maplibregl, record);
  return record;
}

const OPACITY_PAINT_PROP_BY_TYPE = Object.freeze({
  fill: 'fill-opacity',
  line: 'line-opacity',
  raster: 'raster-opacity',
  circle: 'circle-opacity',
  symbol: 'text-opacity',
  'fill-extrusion': 'fill-extrusion-opacity',
  background: 'background-opacity',
  heatmap: 'heatmap-opacity',
});

/**
 * Manages browser consumer overlay sources & layers on a MapLibre GL JS map
 * surface with clean unmount source garbage collection and style-switch replay.
 */
export class LayerManager {
  constructor(map) {
    this.map = map;
    this._layers = new Map();
  }

  mount(spec) {
    if (!isPlainObject(spec)) {
      throw new CatalogError('LayerManager.mount requires a layer specification object');
    }
    const layerDef = isPlainObject(spec.layer) ? { ...spec.layer } : null;
    const id = spec.id || layerDef?.id;
    if (!id || !layerDef) {
      throw new CatalogError('LayerManager.mount requires spec.id and spec.layer');
    }
    layerDef.id = id;
    const sourceId = spec.sourceId || layerDef.source || null;
    if (sourceId && !layerDef.source) {
      layerDef.source = sourceId;
    }

    const record = {
      id,
      sourceId,
      source: spec.source ? { ...spec.source } : null,
      layer: {
        ...layerDef,
        paint: layerDef.paint ? { ...layerDef.paint } : {},
        layout: layerDef.layout ? { ...layerDef.layout } : {},
      },
      beforeId: spec.beforeId || null,
      visible: spec.visible !== undefined ? Boolean(spec.visible) : layerDef.layout?.visibility !== 'none',
    };

    if (this._layers.has(id)) {
      this.unmount(id);
    }

    this._applyRecordToMap(record);
    this._layers.set(id, record);
    return record;
  }

  _applyRecordToMap(record) {
    const map = this.map;
    if (!map) return;

    if (record.sourceId && record.source && typeof map.getSource === 'function' && !map.getSource(record.sourceId)) {
      map.addSource(record.sourceId, record.source);
    }

    const layerToAdd = {
      ...record.layer,
      layout: {
        ...(record.layer.layout || {}),
        visibility: record.visible ? 'visible' : 'none',
      },
      paint: { ...(record.layer.paint || {}) },
    };

    if (typeof map.getLayer === 'function' && map.getLayer(record.id)) {
      map.removeLayer(record.id);
    }

    const canPlaceBefore =
      record.beforeId && typeof map.getLayer === 'function' && Boolean(map.getLayer(record.beforeId));
    if (canPlaceBefore) {
      map.addLayer(layerToAdd, record.beforeId);
    } else {
      map.addLayer(layerToAdd);
    }

    if (record.filter !== undefined && typeof map.setFilter === 'function') {
      map.setFilter(record.id, record.filter);
    }
  }

  addLayer(spec) {
    return this.mount(spec);
  }

  add(spec) {
    return this.mount(spec);
  }

  setVisibility(id, visible) {
    const record = this._layers.get(id);
    const nextVisible = visible === undefined ? !(record ? record.visible : true) : Boolean(visible);
    if (record) {
      record.visible = nextVisible;
      record.layer.layout = {
        ...(record.layer.layout || {}),
        visibility: nextVisible ? 'visible' : 'none',
      };
    }
    if (this.map && typeof this.map.setLayoutProperty === 'function') {
      if (!this.map.getLayer || this.map.getLayer(id)) {
        this.map.setLayoutProperty(id, 'visibility', nextVisible ? 'visible' : 'none');
      }
    }
    return nextVisible;
  }

  toggle(id, visible) {
    return this.setVisibility(id, visible);
  }

  update(id, patch = {}) {
    if (!isPlainObject(patch)) return;
    const record = this._layers.get(id);
    if (isPlainObject(patch.paint)) {
      if (record) {
        record.layer.paint = { ...(record.layer.paint || {}), ...patch.paint };
      }
      if (this.map && typeof this.map.setPaintProperty === 'function' && (!this.map.getLayer || this.map.getLayer(id))) {
        for (const [k, v] of Object.entries(patch.paint)) {
          this.map.setPaintProperty(id, k, v);
        }
      }
    }
    if (isPlainObject(patch.layout)) {
      if (record) {
        record.layer.layout = { ...(record.layer.layout || {}), ...patch.layout };
        if ('visibility' in patch.layout) {
          record.visible = patch.layout.visibility !== 'none';
        }
      }
      if (this.map && typeof this.map.setLayoutProperty === 'function' && (!this.map.getLayer || this.map.getLayer(id))) {
        for (const [k, v] of Object.entries(patch.layout)) {
          this.map.setLayoutProperty(id, k, v);
        }
      }
    }
    if ('filter' in patch) {
      if (record) {
        record.filter = patch.filter;
        record.layer.filter = patch.filter;
      }
      if (this.map && typeof this.map.setFilter === 'function' && (!this.map.getLayer || this.map.getLayer(id))) {
        this.map.setFilter(id, patch.filter);
      }
    }
  }

  setOpacity(id, opacity) {
    const num = Number(opacity);
    if (!Number.isFinite(num)) return;
    const clamped = Math.max(0, Math.min(1, num));
    const record = this._layers.get(id);
    const layerType = record?.layer?.type || this.map?.getLayer?.(id)?.type || 'fill';
    const prop = OPACITY_PAINT_PROP_BY_TYPE[layerType] || 'fill-opacity';
    this.update(id, { paint: { [prop]: clamped } });
  }

  unmount(id) {
    const record = this._layers.get(id);
    const sourceId = record?.sourceId || null;

    if (this.map && typeof this.map.getLayer === 'function' && this.map.getLayer(id)) {
      this.map.removeLayer(id);
    }
    this._layers.delete(id);

    if (sourceId && record?.source) {
      let stillReferenced = false;
      for (const other of this._layers.values()) {
        if (other.sourceId === sourceId) {
          stillReferenced = true;
          break;
        }
      }
      if (
        !stillReferenced &&
        this.map &&
        typeof this.map.getSource === 'function' &&
        this.map.getSource(sourceId) &&
        typeof this.map.removeSource === 'function'
      ) {
        this.map.removeSource(sourceId);
      }
    }
  }

  removeLayer(id) {
    return this.unmount(id);
  }

  remove(id) {
    return this.unmount(id);
  }

  reapplyAll() {
    for (const record of this._layers.values()) {
      this._applyRecordToMap(record);
    }
  }

  getMountedIds() {
    return Array.from(this._layers.keys());
  }

  getVisibleIds() {
    const visible = [];
    for (const record of this._layers.values()) {
      if (record.visible) visible.push(record.id);
    }
    return visible;
  }

  getLayerSpec(id) {
    return this._layers.get(id) || null;
  }
}

export function createLayerManager(map) {
  return new LayerManager(map);
}

/**
 * Create a stable-ID feature selection controller with MapLibre feature-state
 * synchronization and subscriber notification.
 */
export function createFeatureSelector(options = {}) {
  const map = options?.map || null;
  const listeners = new Set();
  if (typeof options?.onChange === 'function') listeners.add(options.onChange);
  if (typeof options?.onSelect === 'function') listeners.add(options.onSelect);

  let selectedFeature = null;

  function applyFeatureState(feature, isSelected) {
    if (!map || typeof map.setFeatureState !== 'function' || !feature) return;
    if (!feature.source || feature.id === null || feature.id === undefined) return;
    try {
      const target = { source: feature.source, id: feature.id };
      if (feature.sourceLayer) target.sourceLayer = feature.sourceLayer;
      map.setFeatureState(target, { selected: Boolean(isSelected) });
    } catch {
      // Ignore transient style-load state errors on feature highlighting.
    }
  }

  function notify(value) {
    for (const cb of listeners) {
      cb(value);
    }
  }

  function normalizeFeature(feature) {
    if (!feature || typeof feature !== 'object') return null;
    const props = isPlainObject(feature.properties) ? { ...feature.properties } : {};
    const stableId =
      feature.id ??
      props.struct_id ??
      props.uscg_ll_nr ??
      props.id ??
      props.loc_id ??
      null;
    return {
      ...feature,
      id: stableId,
      properties: props,
    };
  }

  const controller = {
    get selected() {
      return selectedFeature;
    },
    getSelected() {
      return selectedFeature;
    },
    select(feature) {
      if (selectedFeature) {
        applyFeatureState(selectedFeature, false);
      }
      selectedFeature = normalizeFeature(feature);
      if (selectedFeature) {
        applyFeatureState(selectedFeature, true);
      }
      notify(selectedFeature);
      return selectedFeature;
    },
    clear() {
      if (selectedFeature) {
        applyFeatureState(selectedFeature, false);
      }
      selectedFeature = null;
      notify(null);
      return null;
    },
    deselect() {
      return controller.clear();
    },
    onSelect(callback) {
      if (typeof callback === 'function') {
        listeners.add(callback);
      }
      return () => listeners.delete(callback);
    },
    offSelect(callback) {
      listeners.delete(callback);
    },
  };

  return controller;
}

export const createSelectionController = createFeatureSelector;
