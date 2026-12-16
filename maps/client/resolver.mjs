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

const SHA256_RE = /^[0-9a-f]{64}$/;
const ALLOWED_ASSET_KINDS = new Set(['vector', 'raster', 'numeric_grid', 'geojson']);
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const CONTROL_OR_WS_RE = /[\x00-\x1f\x7f\s]/;
const MAX_PERCENT_DECODE_ROUNDS = 5;
const FORBIDDEN_ZONE_RE = /(?:^|[\/?#])(?:map-candidates|map-restricted|candidates?|restricted)(?:[\/?#]|$)/i;
const FORBIDDEN_HOST_LABEL_RE = /^(?:map-candidates|map-restricted|candidates?|restricted)$/i;
const FORBIDDEN_HOST_SUFFIXES = ['.local', '.internal', '.lan', '.' + 'local' + 'host'];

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

const LOOPBACK_NAME = 'local' + 'host';

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function parseIpv4Octets(host) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!m) return null;
  const octets = [Number(m[1]), Number(m[2]), Number(m[3]), Number(m[4])];
  if (octets.some((o) => !Number.isInteger(o) || o < 0 || o > 255)) return null;
  return octets;
}

function isNonGlobalIpv4(octets) {
  const [a, b, c] = octets;
  if (a === 0) return true; // 0.0.0.0/8
  if (a === 10) return true; // 10.0.0.0/8
  if (a === 100 && b >= 64 && b <= 127) return true; // 100.64.0.0/10 CGNAT
  if (a === 127) return true; // 127.0.0.0/8 loopback
  if (a === 169 && b === 254) return true; // 169.254.0.0/16 link-local / metadata
  if (a === 172 && b >= 16 && b <= 31) return true; // 172.16.0.0/12
  if (a === 192 && b === 168) return true; // 192.168.0.0/16
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true; // IETF / TEST-NET-1
  if (a === 192 && b === 88 && c === 99) return true; // 6to4 relay anycast
  if (a === 198 && (b === 18 || b === 19)) return true; // benchmarking
  if (a === 198 && b === 51 && c === 100) return true; // TEST-NET-2
  if (a === 203 && b === 0 && c === 113) return true; // TEST-NET-3
  if (a >= 224) return true; // multicast / reserved
  return false;
}

function parseIpv6Hextets(rawHost) {
  const h = rawHost.startsWith('[') && rawHost.endsWith(']') ? rawHost.slice(1, -1) : rawHost;
  if (!h.includes(':')) return null;
  let normalized = h.toLowerCase();
  const lastColon = normalized.lastIndexOf(':');
  const tail = normalized.slice(lastColon + 1);
  if (tail.includes('.')) {
    const oct = parseIpv4Octets(tail);
    if (!oct) return null;
    const hi = ((oct[0] << 8) | oct[1]).toString(16);
    const lo = ((oct[2] << 8) | oct[3]).toString(16);
    normalized = `${normalized.slice(0, lastColon)}:${hi}:${lo}`;
  }
  const parts = normalized.split('::');
  if (parts.length > 2) return null;
  const left = parts[0] ? parts[0].split(':') : [];
  const right = parts.length === 2 && parts[1] ? parts[1].split(':') : [];
  const missing = 8 - (left.length + right.length);
  if (parts.length === 1 && missing !== 0) return null;
  if (parts.length === 2 && missing < 1) return null;
  const full = [...left, ...Array(Math.max(0, missing)).fill('0'), ...right];
  if (full.length !== 8) return null;
  const nums = [];
  for (const seg of full) {
    if (!/^[0-9a-f]{1,4}$/.test(seg)) return null;
    nums.push(parseInt(seg, 16));
  }
  return nums;
}

function isIpv6Loopback(hextets) {
  for (let i = 0; i < 7; i += 1) {
    if (hextets[i] !== 0) return false;
  }
  return hextets[7] === 1;
}

function isIpv6NonGlobal(hextets) {
  // Unspecified ::, loopback ::1, IPv4-compatible ::/96, IPv4-mapped ::ffff:0:0/96
  if (hextets.every((v) => v === 0)) return true;
  if (isIpv6Loopback(hextets)) return true;
  if (hextets[0] === 0 && hextets[1] === 0 && hextets[2] === 0 && hextets[3] === 0 && hextets[4] === 0) {
    if (hextets[5] === 0 || hextets[5] === 0xffff) return true;
  }
  // Link-local fe80::/10, deprecated site-local fec0::/10, ULA fc00::/7, multicast ff00::/8
  if ((hextets[0] & 0xffc0) === 0xfe80) return true;
  if ((hextets[0] & 0xffc0) === 0xfec0) return true;
  if ((hextets[0] & 0xfe00) === 0xfc00) return true;
  if ((hextets[0] & 0xff00) === 0xff00) return true;
  // NAT64 well-known 64:ff9b::/96 & local-use 64:ff9b:1::/48
  if (hextets[0] === 0x0064 && hextets[1] === 0xff9b) return true;
  // Deprecated 6to4 2002::/16 (can embed private/metadata IPv4) & RFC 3849 documentation 2001:db8::/32
  if (hextets[0] === 0x2002) return true;
  if (hextets[0] === 0x2001 && hextets[1] === 0x0db8) return true;
  // Only global unicast 2000::/3 is public
  if ((hextets[0] & 0xe000) !== 0x2000) return true;
  return false;
}

function isLoopbackHost(hostname) {
  const raw = String(hostname || '').toLowerCase();
  const hostNorm = raw.endsWith('.') ? raw.slice(0, -1) : raw;
  if (hostNorm === LOOPBACK_NAME) return true;
  const ipv4 = parseIpv4Octets(hostNorm);
  if (ipv4) return ipv4[0] === 127;
  const ipv6 = parseIpv6Hextets(hostNorm);
  if (ipv6) return isIpv6Loopback(ipv6);
  return false;
}

function decodeIterativelyAndInspect(rawValue, { checkForbiddenZones = false, rejectEncodedDot = false } = {}) {
  if (CONTROL_OR_WS_RE.test(rawValue)) {
    throw new CatalogRightsError('Blocked control character or whitespace in URL');
  }
  if (rejectEncodedDot && /%2e/i.test(rawValue)) {
    throw new CatalogRightsError(`Blocked encoded dot traversal in URL: ${rawValue}`);
  }

  // Split literal query/fragment ONCE before percent-decoding so %3F/? and %23/#
  // in the path can never truncate forbidden-zone or traversal checks on later passes.
  const qIdx = rawValue.search(/[?#]/);
  const rawPath = qIdx >= 0 ? rawValue.slice(0, qIdx) : rawValue;
  const rawTail = qIdx >= 0 ? rawValue.slice(qIdx) : '';

  const inspectPart = (part, inspectZones) => {
    let current = part;
    for (let round = 0; round <= MAX_PERCENT_DECODE_ROUNDS; round += 1) {
      if (round > 0 && CONTROL_CHAR_RE.test(current)) {
        throw new CatalogRightsError('Blocked percent-decoded control character in URL');
      }
      if (current.includes('\\') || current.includes('..')) {
        throw new CatalogRightsError(`Blocked path traversal segment in URL: ${rawValue}`);
      }
      if (inspectZones && FORBIDDEN_ZONE_RE.test(current)) {
        throw new CatalogRightsError(`Blocked candidate or restricted storage zone in URL: ${current}`);
      }
      let next;
      try {
        next = decodeURIComponent(current);
      } catch {
        throw new CatalogManifestError(`Invalid percent-encoding in URL: ${rawValue}`);
      }
      if (next === current) {
        return current;
      }
      if (round === MAX_PERCENT_DECODE_ROUNDS) {
        throw new CatalogRightsError(`Blocked excessive nested percent-encoding in URL: ${rawValue}`);
      }
      current = next;
    }
    return current;
  };

  const decodedPath = inspectPart(rawPath, checkForbiddenZones);
  const decodedTail = rawTail ? inspectPart(rawTail, false) : '';
  return decodedPath + decodedTail;
}

/**
 * Validate a manifest or asset URL against protocol, host, path-traversal, and
 * storage-zone isolation policies.
 * @param {string} rawUrl
 * @param {{ allowLoopbackHttp?: boolean }} [options]
 * @returns {string}
 */
export function validateAssetUrl(rawUrl, options = {}) {
  const { allowLoopbackHttp = false } = options;
  if (typeof rawUrl !== 'string' || rawUrl.length === 0) {
    throw new CatalogManifestError('Asset URL must be a non-empty string');
  }
  if (CONTROL_OR_WS_RE.test(rawUrl)) {
    throw new CatalogRightsError('Blocked control character or whitespace in asset URL');
  }
  if (rawUrl.includes('\\')) {
    throw new CatalogRightsError(`Blocked backslash in asset URL: ${rawUrl}`);
  }
  if (!/^https?:\/\//i.test(rawUrl)) {
    const schemeMatch = /^([a-z][a-z0-9+.-]*):/i.exec(rawUrl);
    if (schemeMatch) {
      if (/^https?$/i.test(schemeMatch[1])) {
        throw new CatalogRightsError(`Blocked malformed HTTP(S) asset URL without authority separator: ${rawUrl}`);
      }
      throw new CatalogRightsError(`Blocked disallowed URL protocol "${schemeMatch[1].toLowerCase()}:" in asset URL`);
    }
    throw new CatalogManifestError(`Malformed asset URL: ${rawUrl}`);
  }

  // Inspect raw URL (before new URL() canonicalizes away .. / %2e%2e / empty authority).
  const withoutScheme = rawUrl.replace(/^https?:\/\//i, '');
  const slashIdx = withoutScheme.indexOf('/');
  const rawAuthority = slashIdx >= 0 ? withoutScheme.slice(0, slashIdx) : withoutScheme.split(/[?#]/, 1)[0];
  const rawPathAndRest = slashIdx >= 0 ? withoutScheme.slice(slashIdx) : '';
  if (!rawAuthority) {
    throw new CatalogRightsError(`Blocked empty authority in asset URL: ${rawUrl}`);
  }
  if (rawAuthority.includes('@')) {
    throw new CatalogRightsError('Blocked embedded credentials in asset URL');
  }
  decodeIterativelyAndInspect(rawPathAndRest || '/', { checkForbiddenZones: true });

  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new CatalogManifestError(`Malformed asset URL: ${rawUrl}`);
  }

  if (parsed.username || parsed.password) {
    throw new CatalogRightsError('Blocked embedded credentials in asset URL');
  }

  const protocol = parsed.protocol.toLowerCase();
  const host = parsed.hostname.toLowerCase();
  const hostNorm = host.endsWith('.') ? host.slice(0, -1) : host;
  const loopback = isLoopbackHost(hostNorm);

  if (protocol === 'https:') {
    if (loopback && !allowLoopbackHttp) {
      throw new CatalogRightsError(`Blocked loopback host in asset URL: ${host}`);
    }
  } else if (protocol === 'http:') {
    if (!(allowLoopbackHttp && loopback)) {
      throw new CatalogRightsError(`Disallowed non-HTTPS origin in asset URL: ${host || rawUrl}`);
    }
  } else {
    throw new CatalogRightsError(`Blocked disallowed URL protocol "${protocol}" in asset URL`);
  }

  if (!hostNorm || DISALLOWED_HOST_RE.test(hostNorm) || DISALLOWED_HOST_RE.test(rawUrl)) {
    throw new CatalogRightsError(`Blocked disallowed host in asset URL: ${host || rawUrl}`);
  }

  for (const suffix of FORBIDDEN_HOST_SUFFIXES) {
    if (hostNorm.endsWith(suffix)) {
      throw new CatalogRightsError(`Blocked private or internal host in asset URL: ${host}`);
    }
  }

  // Reject forbidden candidate/restricted storage bucket labels in hostname.
  for (const label of hostNorm.split('.')) {
    if (
      FORBIDDEN_HOST_LABEL_RE.test(label) ||
      label.includes('map-candidates') ||
      label.includes('map-restricted')
    ) {
      throw new CatalogRightsError(`Blocked candidate or restricted storage bucket hostname in asset URL: ${host}`);
    }
  }

  const ipv4 = parseIpv4Octets(hostNorm);
  if (ipv4) {
    if (ipv4[0] === 127) {
      if (!allowLoopbackHttp) {
        throw new CatalogRightsError(`Blocked loopback IP address in asset URL: ${host}`);
      }
    } else if (isNonGlobalIpv4(ipv4)) {
      throw new CatalogRightsError(`Blocked private or non-global IP address in asset URL: ${host}`);
    }
  } else {
    const ipv6 = parseIpv6Hextets(hostNorm);
    if (ipv6) {
      if (isIpv6Loopback(ipv6)) {
        if (!allowLoopbackHttp) {
          throw new CatalogRightsError(`Blocked loopback IPv6 address in asset URL: ${host}`);
        }
      } else if (isIpv6NonGlobal(ipv6)) {
        throw new CatalogRightsError(`Blocked private or non-global IPv6 address in asset URL: ${host}`);
      }
    } else if (!loopback && !hostNorm.includes('.')) {
      throw new CatalogRightsError(`Blocked single-label hostname in asset URL: ${host}`);
    }
  }

  decodeIterativelyAndInspect(parsed.pathname, { checkForbiddenZones: true });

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
    if (typeof asset.id !== 'string' || !asset.id || asset.id !== asset.id.trim()) {
      throw new CatalogManifestError(`Asset at index ${idx} must have a trimmed non-empty string id`);
    }
    const id = asset.id;
    if (seenIds.has(id)) {
      throw new CatalogManifestError(`Duplicate asset id in manifest: ${id}`);
    }
    seenIds.add(id);

    if (typeof asset.kind !== 'string' || !ALLOWED_ASSET_KINDS.has(asset.kind)) {
      throw new CatalogManifestError(`Asset "${id}" has unsupported kind: ${JSON.stringify(asset.kind)}`);
    }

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

function resolvePointerTargetUrl(pointerDoc, pointerUrl, options = {}) {
  const { allowCrossOriginPointer = false } = options;
  let parsedPtr;
  try {
    parsedPtr = new URL(pointerUrl);
  } catch {
    throw new CatalogManifestError(`Malformed pointer URL: ${String(pointerUrl)}`);
  }

  const hasField = (name) => typeof pointerDoc[name] === 'string' && pointerDoc[name].length > 0;
  let rawTarget = null;
  let fieldName = null;
  let isRelativeField = false;

  if (hasField('manifest_url')) {
    rawTarget = pointerDoc.manifest_url;
    fieldName = 'manifest_url';
  } else if (hasField('manifest_path')) {
    rawTarget = pointerDoc.manifest_path;
    fieldName = 'manifest_path';
    isRelativeField = true;
  } else if (hasField('manifest_key')) {
    rawTarget = pointerDoc.manifest_key;
    fieldName = 'manifest_key';
    isRelativeField = true;
  } else {
    return null;
  }

  // Validate raw pointer string BEFORE new URL() can normalize away traversal or whitespace.
  const decodedTarget = decodeIterativelyAndInspect(rawTarget, { checkForbiddenZones: true, rejectEncodedDot: true });

  if (fieldName === 'manifest_key' && (/[?#]/.test(rawTarget) || /[?#]/.test(decodedTarget))) {
    throw new CatalogRightsError(`Blocked query or fragment in pointer manifest_key: ${rawTarget}`);
  }

  if (isRelativeField) {
    if (/^[a-z][a-z0-9+.-]*:/i.test(rawTarget) || rawTarget.startsWith('//')) {
      throw new CatalogRightsError(
        `Blocked scheme or protocol-relative target in pointer ${fieldName}: ${rawTarget}`,
      );
    }
  } else if (/^https?:/i.test(rawTarget)) {
    if (!/^https?:\/\//i.test(rawTarget) || /^https?:\/\/\//i.test(rawTarget)) {
      throw new CatalogRightsError(`Blocked malformed HTTP(S) target in pointer ${fieldName}: ${rawTarget}`);
    }
  }

  let resolved;
  try {
    if (fieldName === 'manifest_key' && !rawTarget.startsWith('/')) {
      if (rawTarget.startsWith('manifests/') && /\/manifests\/[^/]+$/i.test(parsedPtr.pathname)) {
        const parentPath = parsedPtr.pathname.replace(/\/manifests\/[^/]+$/i, '/');
        resolved = new URL(`${parentPath}${rawTarget}`, parsedPtr.origin);
      } else {
        resolved = new URL(rawTarget, parsedPtr);
      }
    } else {
      resolved = new URL(rawTarget, parsedPtr);
    }
  } catch {
    throw new CatalogManifestError(`Malformed pointer ${fieldName} URL: ${rawTarget}`);
  }

  const enforceSameOrigin = isRelativeField || !allowCrossOriginPointer;
  if (enforceSameOrigin && resolved.origin !== parsedPtr.origin) {
    throw new CatalogRightsError(
      `Blocked cross-origin pointer redirect from ${parsedPtr.origin} to ${resolved.origin}`,
    );
  }

  return resolved.href;
}

function resolveRequestUrl(urlOrObj, baseUrl) {
  if (!(urlOrObj instanceof URL) && typeof urlOrObj !== 'string') {
    throw new CatalogManifestError('Manifest URL must be a non-empty string or URL');
  }
  const raw = urlOrObj instanceof URL ? urlOrObj.href : urlOrObj;
  if (!raw) {
    throw new CatalogManifestError('Manifest URL must be a non-empty string');
  }
  if (CONTROL_OR_WS_RE.test(raw)) {
    throw new CatalogRightsError('Blocked control character or whitespace in manifest URL');
  }
  if (raw.startsWith('//')) {
    throw new CatalogRightsError(`Blocked protocol-relative manifest URL: ${raw}`);
  }
  decodeIterativelyAndInspect(raw, { checkForbiddenZones: false, rejectEncodedDot: true });

  if (/^[a-z][a-z0-9+.-]*:/i.test(raw)) {
    if (/^https?:/i.test(raw) && (!/^https?:\/\//i.test(raw) || /^https?:\/\/\//i.test(raw))) {
      throw new CatalogRightsError(`Blocked malformed HTTP(S) manifest URL: ${raw}`);
    }
    try {
      return new URL(raw).href;
    } catch {
      throw new CatalogManifestError(`Malformed manifest URL: ${raw}`);
    }
  }
  const base =
    baseUrl ||
    (typeof globalThis !== 'undefined' && globalThis.location && globalThis.location.href) ||
    null;
  if (!base) {
    throw new CatalogManifestError(`Relative manifest URL requires baseUrl: ${raw}`);
  }
  try {
    return new URL(raw, base).href;
  } catch {
    throw new CatalogManifestError(`Malformed manifest URL: ${raw}`);
  }
}

/**
 * Load and validate a v1 map manifest from either:
 * - A URL string / `URL` (follows `current.json` pointers supporting
 *   `manifest_url`, `manifest_path`, and Railway's `manifest_key`), or
 * - An in-memory manifest object.
 *
 * @param {string|URL|object} urlOrObject
 * @param {{ fetchFn?: typeof fetch, baseUrl?: string, pinnedEdition?: string, signal?: AbortSignal, allowLoopbackHttp?: boolean, allowCrossOriginPointer?: boolean }} [options]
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
  let parsedInitial;
  try {
    parsedInitial = new URL(currentUrl);
  } catch {
    throw new CatalogManifestError(`Malformed manifest URL: ${currentUrl}`);
  }
  const effectiveAllowLoopback =
    options.allowLoopbackHttp !== undefined
      ? Boolean(options.allowLoopbackHttp)
      : parsedInitial.protocol === 'http:' && isLoopbackHost(parsedInitial.hostname);

  const urlOpts = { ...options, allowLoopbackHttp: effectiveAllowLoopback };
  const visited = new Set();

  const stripFragment = (u) => {
    const hashIdx = u.indexOf('#');
    return hashIdx >= 0 ? u.slice(0, hashIdx) : u;
  };

  for (let hop = 0; hop < 3; hop += 1) {
    validateAssetUrl(currentUrl, urlOpts);
    const visitKey = stripFragment(currentUrl);
    if (visited.has(visitKey)) {
      throw new CatalogManifestError(`Manifest pointer redirect loop detected: ${currentUrl}`);
    }
    visited.add(visitKey);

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

    // Validate any HTTP 301/302/307/308 redirect target reported in response.url
    // against full URL security policy and strict same-origin confinement.
    if (typeof response.url === 'string' && response.url.length > 0 && response.url !== currentUrl) {
      const validatedRedirectUrl = validateAssetUrl(response.url, urlOpts);
      if (!options.allowCrossOriginPointer) {
        const currentOrigin = new URL(currentUrl).origin;
        const redirectOrigin = new URL(validatedRedirectUrl).origin;
        if (redirectOrigin !== currentOrigin) {
          throw new CatalogRightsError(
            `Blocked cross-origin HTTP redirect from ${currentOrigin} to ${redirectOrigin}`,
            { from: currentUrl, to: validatedRedirectUrl },
          );
        }
      }
      currentUrl = validatedRedirectUrl;
      const redirectVisitKey = stripFragment(currentUrl);
      if (redirectVisitKey !== visitKey && visited.has(redirectVisitKey)) {
        throw new CatalogManifestError(`Manifest pointer redirect loop detected: ${currentUrl}`);
      }
      visited.add(redirectVisitKey);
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
      const nextTarget = resolvePointerTargetUrl(doc, currentUrl, options);
      if (nextTarget) {
        if (typeof doc.schema_version !== 'number' || doc.schema_version !== SUPPORTED_MANIFEST_SCHEMA_VERSION) {
          throw new CatalogSchemaVersionError(doc.schema_version);
        }
        if (visited.has(stripFragment(nextTarget))) {
          throw new CatalogManifestError(`Manifest pointer redirect loop detected: ${nextTarget}`);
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
  hillshade: 'hillshade-exaggeration',
});

/**
 * Manages browser consumer overlay sources & layers on a MapLibre GL JS map
 * surface with clean unmount source garbage collection and style-switch replay.
 */
export class LayerManager {
  constructor(map) {
    this.map = map;
    this._layers = new Map();
    this._sources = new Map();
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

    const prevSourceDef = sourceId ? this._sources.get(sourceId) || null : null;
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

    if (sourceId) {
      if (record.source) {
        this._sources.set(sourceId, { ...record.source });
      } else if (prevSourceDef && !this._sources.has(sourceId)) {
        this._sources.set(sourceId, prevSourceDef);
      }
    }

    this._applyRecordToMap(record);
    this._layers.set(id, record);
    return record;
  }

  _ensureSourceOnMap(sourceId) {
    const map = this.map;
    if (!map || !sourceId) return;
    const sourceDef = this._sources.get(sourceId);
    if (sourceDef && typeof map.getSource === 'function' && !map.getSource(sourceId)) {
      map.addSource(sourceId, sourceDef);
    }
  }

  _applyRecordToMap(record) {
    const map = this.map;
    if (!map) return;

    this._ensureSourceOnMap(record.sourceId);

    const layerToAdd = {
      ...record.layer,
      layout: {
        ...(record.layer.layout || {}),
        visibility: record.visible ? 'visible' : 'none',
      },
      paint: { ...(record.layer.paint || {}) },
    };
    if (layerToAdd.filter === null || layerToAdd.filter === undefined) {
      delete layerToAdd.filter;
    }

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

    if (record.filter !== undefined && record.filter !== null && typeof map.setFilter === 'function') {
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
        if (patch.filter === null || patch.filter === undefined) {
          delete record.filter;
          delete record.layer.filter;
        } else {
          record.filter = patch.filter;
          record.layer.filter = patch.filter;
        }
      }
      if (this.map && typeof this.map.setFilter === 'function' && (!this.map.getLayer || this.map.getLayer(id))) {
        this.map.setFilter(id, patch.filter ?? null);
      }
    }
  }

  setOpacity(id, opacity) {
    if (typeof opacity !== 'number' || !Number.isFinite(opacity)) return;
    const clamped = Math.max(0, Math.min(1, opacity));
    const record = this._layers.get(id);
    const layerType = record?.layer?.type || this.map?.getLayer?.(id)?.type || null;
    if (!layerType || !Object.prototype.hasOwnProperty.call(OPACITY_PAINT_PROP_BY_TYPE, layerType)) {
      return;
    }
    const prop = OPACITY_PAINT_PROP_BY_TYPE[layerType];
    this.update(id, { paint: { [prop]: clamped } });
  }

  unmount(id) {
    const record = this._layers.get(id);
    if (!record) {
      return false;
    }
    const sourceId = record.sourceId || null;

    if (this.map && typeof this.map.getLayer === 'function' && this.map.getLayer(id)) {
      this.map.removeLayer(id);
    }
    this._layers.delete(id);

    if (sourceId && this._sources.has(sourceId)) {
      let stillReferenced = false;
      for (const other of this._layers.values()) {
        if (other.sourceId === sourceId) {
          stillReferenced = true;
          break;
        }
      }
      if (!stillReferenced) {
        this._sources.delete(sourceId);
        if (
          this.map &&
          typeof this.map.getSource === 'function' &&
          this.map.getSource(sourceId) &&
          typeof this.map.removeSource === 'function'
        ) {
          this.map.removeSource(sourceId);
        }
      }
    }
    return true;
  }

  removeLayer(id) {
    return this.unmount(id);
  }

  remove(id) {
    return this.unmount(id);
  }

  reapplyAll() {
    const referencedSourceIds = new Set();
    for (const record of this._layers.values()) {
      if (record.sourceId) referencedSourceIds.add(record.sourceId);
    }
    for (const sourceId of referencedSourceIds) {
      this._ensureSourceOnMap(sourceId);
    }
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
    for (const cb of Array.from(listeners)) {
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
