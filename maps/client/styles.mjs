/**
 * Four switchable MapLibre Style Spec v8 cartographic styles for Town of
 * Provincetown coastal maps (`#203`):
 *   - `forecast` (muted default with `weather-overlay-anchor` below haloed labels)
 *   - `nautical` (Tideline-style NOAA ENC chart with client-side ft/m depth units & "Not for navigation")
 *   - `satellite` (direct-access #200 GIBS/EOX/MassGIS imagery over always-present vector fallback)
 *   - `terrain` (NAVD88 topobathymetric shaded relief & Terrarium hillshade over vector coastline/labels)
 */

export const DEFAULT_STYLE_ID = 'forecast';
export const DEFAULT_STYLE = DEFAULT_STYLE_ID;
export const STYLE_IDS = Object.freeze(['forecast', 'nautical', 'satellite', 'terrain']);
export const WEATHER_OVERLAY_ANCHOR_ID = 'weather-overlay-anchor';
export const GLYPHS_URL = 'https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf';

export const IMAGERY_PROVIDER_HOSTS = Object.freeze([
  'tiles.arcgis.com',
  'tiles.maps.eox.at',
  'gibs.earthdata.nasa.gov',
]);

const DELIVERY_BASE = 'https://maps-delivery-production.up.railway.app/v1/maps/editions';

export const DEFAULT_LIVE_SOURCES = Object.freeze({
  'basemap.global': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/basemap.global/2026-12-16.1/global-basemap.pmtiles`,
    bounds: [-180.0, -85.0511, 180.0, 85.0511],
    minzoom: 0,
    maxzoom: 5,
    attribution: 'Natural Earth (Public Domain)',
  }),
  'basemap.protomaps-new-england': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/basemap.protomaps-new-england/2026-12-16.1/protomaps-new-england.pmtiles`,
    bounds: [-74.0, 40.5, -66.5, 47.6],
    minzoom: 0,
    maxzoom: 14,
    attribution: 'OpenStreetMap contributors (ODbL) · Protomaps',
  }),
  'basemap.nautical-shoals': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/basemap.nautical-shoals/2026-12-16.1/shoals-new-england.pmtiles`,
    bounds: [-74.0, 40.5, -66.5, 47.6],
    minzoom: 0,
    maxzoom: 9,
    attribution: 'NOAA Electronic Navigational Charts (MLLW) — Not for navigation',
  }),
  'basemap.nautical-enc-detail': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/basemap.nautical-enc-detail/2026-12-16.1/noaa-enc-new-england.pmtiles`,
    bounds: [-74.0, 40.5, -66.5, 47.6],
    minzoom: 10,
    maxzoom: 14,
    attribution: 'NOAA Electronic Navigational Charts (MLLW) — Not for navigation',
  }),
  'local.buildings': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/local.buildings/2026-12-16.1/buildings.pmtiles`,
    bounds: [-70.243888, 42.021063, -70.147373, 42.081014],
    minzoom: 12,
    maxzoom: 16,
    attribution: 'MassGIS / Town of Provincetown',
  }),
  'local.roads-pier': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/local.roads-pier/2026-12-16.1/roads-pier.pmtiles`,
    bounds: [-70.227075, 42.022799, -70.146988, 42.079287],
    minzoom: 11,
    maxzoom: 17,
    attribution: 'MassDOT / MassGIS / Town of Provincetown',
  }),
  'terrain.topobathy-terrarium': Object.freeze({
    type: 'raster-dem',
    url: `pmtiles://${DELIVERY_BASE}/terrain.topobathy-terrarium/2026-12-16.1/topobathy-terrarium.pmtiles`,
    encoding: 'terrarium',
    tileSize: 256,
    bounds: [-70.258694, 42.012046, -70.139311, 42.090214],
    minzoom: 10,
    maxzoom: 14,
    attribution: 'Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM (NAVD88)',
  }),
  'terrain.topobathy-hillshade': Object.freeze({
    type: 'raster',
    url: `pmtiles://${DELIVERY_BASE}/terrain.topobathy-hillshade/2026-12-16.1/topobathy-hillshade.pmtiles`,
    tileSize: 256,
    bounds: [-70.258694, 42.012046, -70.139311, 42.090214],
    minzoom: 10,
    maxzoom: 14,
    attribution: 'Town of Provincetown · USGS 3DEP · NOAA NCEI CUDEM (NAVD88)',
  }),
  'marine.local-features': Object.freeze({
    type: 'vector',
    url: `pmtiles://${DELIVERY_BASE}/marine.local-features/2026-12-16.1/marine.pmtiles`,
    bounds: [-70.243102, 42.02122, -70.1529, 42.06232],
    minzoom: 10,
    maxzoom: 16,
    attribution: 'USCG Light List · MassDEP · MA CZM · Town of Provincetown — Not for navigation',
  }),
  'imagery.satellite-gibs-bluemarble': Object.freeze({
    type: 'raster',
    tiles: [
      'https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/BlueMarble_ShadedRelief_Bathymetry/default/GoogleMapsCompatible_Level8/{z}/{y}/{x}.jpeg',
    ],
    tileSize: 256,
    bounds: [-180.0, -85.051129, 180.0, 85.051129],
    minzoom: 0,
    maxzoom: 8,
    attribution: 'NASA Blue Marble (GIBS)',
  }),
  'imagery.satellite-eox-s2cloudless': Object.freeze({
    type: 'raster',
    tiles: ['https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg'],
    tileSize: 256,
    bounds: [-180.0, -85.051129, 180.0, 85.051129],
    minzoom: 7,
    maxzoom: 13,
    attribution: 'EOxCloudless by EOX IT Services GmbH (CC BY 4.0) / EOX::Maps',
  }),
  'imagery.aerial-massgis-2023': Object.freeze({
    type: 'raster',
    tiles: [
      'https://tiles.arcgis.com/tiles/hGdibHYSPO59RG1h/arcgis/rest/services/orthos2023/MapServer/tile/{z}/{y}/{x}',
    ],
    tileSize: 256,
    bounds: [-70.2585, 42.023, -70.1393, 42.0902],
    minzoom: 14,
    maxzoom: 18,
    attribution: 'MassGIS Spring 2023 Statewide Orthoimagery · Commonwealth of Massachusetts EOEA',
  }),
});

export const STYLE_CATALOG = Object.freeze({
  forecast: Object.freeze({
    id: 'forecast',
    name: 'Forecast',
    label: 'Forecast',
    description: 'Muted coastal vector basemap designed to keep weather shading and coastal overlays legible.',
    attribution:
      'OpenStreetMap contributors (ODbL) · Protomaps · Natural Earth · MassGIS · NOAA · Town of Provincetown',
    warning: null,
    warnings: Object.freeze([]),
    disclaimers: Object.freeze([]),
    datumNote: 'Horizontal display EPSG:3857; local engineering reference EPSG:2249 (ftUS).',
    fallbackBadge: null,
  }),
  nautical: Object.freeze({
    id: 'nautical',
    name: 'Nautical',
    label: 'Nautical',
    description: 'Tideline-style nautical chart displaying NOAA ENC shoals, bathymetry contours, soundings, and USCG aids.',
    attribution:
      'NOAA Electronic Navigational Charts (MLLW 1983-2001) · USCG Light List · OpenStreetMap (ODbL) · Natural Earth · Town of Provincetown',
    warning: 'Not for navigation — reference chart display only (NOAA ENC MLLW 1983-2001).',
    warnings: Object.freeze([
      'Not for navigation — reference chart display only (NOAA ENC MLLW 1983-2001).',
    ]),
    disclaimers: Object.freeze([
      'Soundings and bathymetry are referenced to MLLW (1983-2001 NTDE) and converted client-side between feet and meters.',
    ]),
    datumNote: 'NOAA ENC MLLW (1983-2001 NTDE, positive down).',
    fallbackBadge: null,
  }),
  satellite: Object.freeze({
    id: 'satellite',
    name: 'Satellite',
    label: 'Satellite',
    description: 'Direct-access global satellite and Spring 2023 MassGIS Provincetown aerial orthophotography with vector fallback.',
    attribution:
      'MassGIS Spring 2023 Statewide Orthoimagery · EOxCloudless (CC BY 4.0) · NASA Blue Marble (GIBS) · OpenStreetMap (ODbL) · Town of Provincetown',
    warning: null,
    warnings: Object.freeze([]),
    disclaimers: Object.freeze([
      'Spring 2023 orthophotos capture a single flight water level (+4.35 ft NAVD88) and are not a live tide gauge.',
    ]),
    datumNote: 'Direct third-party WMTS/XYZ streaming only; never mirrored in Town object storage.',
    fallbackBadge: 'Imagery unavailable — showing vector fallback',
  }),
  terrain: Object.freeze({
    id: 'terrain',
    name: 'Terrain',
    label: 'Terrain',
    description: 'Fused NAVD88 topobathymetric shaded relief combining USGS 3DEP 1m LiDAR, NOAA CUDEM, and cleared pier bathymetry.',
    attribution:
      'USGS 3DEP 1m LiDAR · NOAA NCEI CUDEM 2021v1 · MassGIS · OpenStreetMap (ODbL) · Town of Provincetown',
    warning: 'Topobathymetry in NAVD88 (epoch 1988, positive up). Not for navigation.',
    warnings: Object.freeze([
      'Topobathymetry in NAVD88 (epoch 1988, positive up). Not for navigation.',
    ]),
    disclaimers: Object.freeze([
      'Visual shaded relief and Terrarium DEM are referenced to NAVD88 (positive up). Vector coastline and labels remain visible if relief tiles are unavailable.',
    ]),
    datumNote: 'NAVD88 (epoch 1988, positive up).',
    fallbackBadge: 'Terrain relief unavailable — showing vector coastline and labels',
  }),
});

export const STYLES = STYLE_CATALOG;

function normalizeStyleId(rawId) {
  if (rawId === undefined || rawId === null) {
    return { id: DEFAULT_STYLE_ID, fallbackApplied: false };
  }
  if (typeof rawId !== 'string') {
    return { id: DEFAULT_STYLE_ID, fallbackApplied: true };
  }
  const key = rawId.trim().toLowerCase();
  if (!key) {
    return { id: DEFAULT_STYLE_ID, fallbackApplied: false };
  }
  if (Object.prototype.hasOwnProperty.call(STYLE_CATALOG, key)) {
    return { id: key, fallbackApplied: false };
  }
  return { id: DEFAULT_STYLE_ID, fallbackApplied: true };
}

/**
 * Retrieve public metadata, attributions, warnings, and disclaimers for a style.
 */
export function getStyleMetadata(styleId) {
  const { id, fallbackApplied } = normalizeStyleId(styleId);
  const entry = STYLE_CATALOG[id];
  return {
    ...entry,
    fallbackApplied,
  };
}

export const getStyleMeta = getStyleMetadata;

/**
 * Check whether a URL targets one of the three #200 direct-access imagery hosts.
 */
export function isImageryProviderUrl(url) {
  if (typeof url !== 'string' || !url.trim()) return false;
  try {
    const host = new URL(url).hostname.toLowerCase();
    return IMAGERY_PROVIDER_HOSTS.includes(host);
  } catch {
    return false;
  }
}

/**
 * Check whether a URL or error message references topobathy relief/terrarium assets.
 */
export function isReliefProviderUrl(urlOrMessage) {
  if (typeof urlOrMessage !== 'string') return false;
  return /(?:topobathy-(?:hillshade|terrarium)|relief|terrarium|shaded)/i.test(urlOrMessage);
}

function cloneSourceDef(src) {
  const out = { ...src };
  if (Array.isArray(src.tiles)) out.tiles = [...src.tiles];
  if (Array.isArray(src.bounds)) out.bounds = [...src.bounds];
  delete out.mapLibreCompatible;
  delete out.assetId;
  return out;
}

function resolveAvailableSources(options = {}) {
  const merged = {};
  for (const [id, def] of Object.entries(DEFAULT_LIVE_SOURCES)) {
    merged[id] = cloneSourceDef(def);
  }

  let provided = null;
  if (options?.resolver && typeof options.resolver.resolveAllSources === 'function') {
    provided = options.resolver.resolveAllSources({ mapLibreOnly: true });
  } else if (options?.sources && typeof options.sources === 'object') {
    provided = options.sources;
  }

  if (provided) {
    for (const [id, def] of Object.entries(provided)) {
      if (!def || typeof def !== 'object' || def.mapLibreCompatible === false) continue;
      if (!['vector', 'raster', 'raster-dem', 'geojson'].includes(def.type)) continue;
      merged[id] = cloneSourceDef(def);
    }
  }
  return merged;
}

function pickUsedSources(allSources, layers) {
  const used = {};
  for (const layer of layers) {
    if (layer.source && allSources[layer.source]) {
      used[layer.source] = cloneSourceDef(allSources[layer.source]);
    }
  }
  return used;
}

function normalizeDepthUnit(unit = 'ft') {
  const u = typeof unit === 'string' ? unit.trim().toLowerCase() : '';
  if (u === 'm' || u === 'meter' || u === 'meters') return 'm';
  return 'ft';
}

function isValidNumericExpr(field) {
  return [
    'any',
    ['==', ['typeof', ['get', field]], 'number'],
    [
      'all',
      ['==', ['typeof', ['get', field]], 'string'],
      ['!=', ['get', field], ''],
      ['!=', ['to-number', ['get', field], -999999], -999999],
    ],
  ];
}

function depthSoundingTextField(unit = 'ft') {
  const normalized = normalizeDepthUnit(unit);
  const depthMetersExpr = [
    'case',
    isValidNumericExpr('VALSOU'),
    ['to-number', ['get', 'VALSOU'], 0],
    isValidNumericExpr('DEPTH'),
    ['to-number', ['get', 'DEPTH'], 0],
    0,
  ];
  if (normalized === 'm') {
    return [
      'concat',
      ['to-string', ['/', ['round', ['*', depthMetersExpr, 10]], 10]],
      ' m',
    ];
  }
  return [
    'concat',
    ['to-string', ['round', ['*', depthMetersExpr, 3.28084]]],
    ' ft',
  ];
}

function buildWeatherOverlayAnchorLayer() {
  return {
    id: WEATHER_OVERLAY_ANCHOR_ID,
    type: 'line',
    source: 'basemap.protomaps-new-england',
    'source-layer': 'boundaries',
    filter: ['==', ['get', '__weather_anchor__'], '__slot__'],
    layout: { visibility: 'none' },
    paint: { 'line-opacity': 0 },
  };
}

function buildDeduplicatedLocalRoadLabels({ textColor = '#2b3b4b', haloColor = '#ffffff', haloWidth = 1.8 } = {}) {
  return [
    {
      id: 'local-roads-label-route6',
      type: 'symbol',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 11,
      maxzoom: 17,
      filter: ['all', ['==', ['get', 'cls'], 'route6'], ['has', 'name']],
      layout: {
        'symbol-placement': 'line',
        'symbol-spacing': 420,
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 11, 10.5, 15, 12.5],
        'text-max-angle': 30,
        'text-padding': 6,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': textColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: 'local-roads-label-commercial-arterial',
      type: 'symbol',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 13,
      maxzoom: 17,
      filter: ['all', ['in', ['get', 'cls'], ['literal', ['commercial', 'arterial']]], ['has', 'name']],
      layout: {
        'symbol-placement': 'line',
        'symbol-spacing': 340,
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 13, 11, 16, 13],
        'text-max-angle': 30,
        'text-padding': 5,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': textColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: 'local-roads-label-local',
      type: 'symbol',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 15,
      maxzoom: 17,
      filter: ['all', ['==', ['get', 'cls'], 'local'], ['has', 'name']],
      layout: {
        'symbol-placement': 'line',
        'symbol-spacing': 260,
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Regular'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 15, 10, 17, 12],
        'text-max-angle': 30,
        'text-padding': 4,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': textColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: 'local-trails-label',
      type: 'symbol',
      source: 'local.roads-pier',
      'source-layer': 'trails',
      minzoom: 14,
      maxzoom: 17,
      filter: ['has', 'name'],
      layout: {
        'symbol-placement': 'line',
        'symbol-spacing': 360,
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Regular'],
        'text-size': 10.5,
        'text-padding': 5,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': textColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: 'local-pier-label',
      type: 'symbol',
      source: 'local.roads-pier',
      'source-layer': 'pier',
      minzoom: 15,
      maxzoom: 17,
      filter: [
        'all',
        ['has', 'name'],
        [
          'in',
          ['get', 'category'],
          ['literal', ['pier_deck', 'finger_pier', 'building', 'ferry_barge', 'wave_attenuator', 'marina_float']],
        ],
      ],
      layout: {
        'symbol-placement': 'point',
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': 11,
        'text-padding': 6,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': textColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
  ];
}

function buildPlaceAndNavLabels({
  prefix,
  placeColor = '#1c2b3a',
  navColor = '#0c4a6e',
  haloColor = '#ffffff',
  haloWidth = 1.8,
} = {}) {
  return [
    {
      id: `${prefix}-global-places-label`,
      type: 'symbol',
      source: 'basemap.global',
      'source-layer': 'places',
      minzoom: 1,
      maxzoom: 6,
      filter: ['has', 'name'],
      layout: {
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 2, 10, 5, 12],
        'text-padding': 4,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': placeColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: `${prefix}-ne-places-label`,
      type: 'symbol',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'places',
      minzoom: 5,
      maxzoom: 14,
      filter: ['has', 'name'],
      layout: {
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 5, 10.5, 12, 13.5],
        'text-padding': 4,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': placeColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
    {
      id: `${prefix}-nav-aids-label`,
      type: 'symbol',
      source: 'marine.local-features',
      'source-layer': 'nav_aids',
      minzoom: 11,
      maxzoom: 17,
      filter: ['has', 'name'],
      layout: {
        'text-field': ['get', 'name'],
        'text-font': ['Noto Sans Medium'],
        'text-size': 10.5,
        'text-offset': [0, 1.1],
        'text-anchor': 'top',
        'text-padding': 4,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': navColor,
        'text-halo-color': haloColor,
        'text-halo-width': haloWidth,
      },
    },
  ];
}

function buildForecastLayers() {
  return [
    {
      id: 'forecast-background',
      type: 'background',
      paint: { 'background-color': '#dce7ee' },
    },
    {
      id: 'forecast-global-ocean',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'ocean',
      maxzoom: 6,
      paint: { 'fill-color': '#dce7ee' },
    },
    {
      id: 'forecast-global-land',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'land',
      maxzoom: 6,
      paint: { 'fill-color': '#eef1ee' },
    },
    {
      id: 'forecast-ne-water',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'water',
      paint: { 'fill-color': '#d7e4ec' },
    },
    {
      id: 'forecast-ne-earth',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'earth',
      paint: { 'fill-color': '#eef1ee' },
    },
    {
      id: 'forecast-ne-boundaries',
      type: 'line',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'boundaries',
      paint: { 'line-color': '#b8c4ce', 'line-width': 1, 'line-dasharray': [3, 2] },
    },
    {
      id: 'forecast-eelgrass',
      type: 'fill',
      source: 'marine.local-features',
      'source-layer': 'eelgrass',
      minzoom: 11,
      layout: { visibility: 'none' },
      paint: { 'fill-color': '#7ab79c', 'fill-opacity': 0.32, 'fill-outline-color': '#3f7d63' },
    },
    {
      id: 'forecast-historical-shorelines',
      type: 'line',
      source: 'marine.local-features',
      'source-layer': 'historical_shorelines',
      minzoom: 11,
      layout: { visibility: 'none' },
      paint: {
        'line-color': [
          'match',
          ['get', 'survey_year'],
          1933,
          '#b45309',
          1994,
          '#7c3aed',
          2018,
          '#0284c7',
          '#475569',
        ],
        'line-width': 2,
        'line-dasharray': [4, 2],
      },
    },
    {
      id: 'forecast-ne-roads',
      type: 'line',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'roads',
      minzoom: 7,
      maxzoom: 13,
      paint: { 'line-color': '#cfd6dc', 'line-width': ['interpolate', ['linear'], ['zoom'], 7, 0.6, 13, 1.5] },
    },
    {
      id: 'forecast-local-roads',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 11,
      paint: {
        'line-color': ['match', ['get', 'cls'], 'route6', '#b8c3ce', 'commercial', '#c2ccd4', '#d4dce2'],
        'line-width': ['interpolate', ['linear'], ['zoom'], 11, 0.8, 15, 2.2, 17, 4],
      },
    },
    {
      id: 'forecast-local-trails',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'trails',
      minzoom: 13,
      paint: { 'line-color': '#9eb3a2', 'line-width': 1.2, 'line-dasharray': [2, 2] },
    },
    {
      id: 'forecast-coastal-structures',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'coastal_structures',
      minzoom: 12,
      paint: { 'line-color': '#7c8b96', 'line-width': 2 },
    },
    {
      id: 'forecast-local-pier',
      type: 'fill',
      source: 'local.roads-pier',
      'source-layer': 'pier',
      minzoom: 12,
      paint: { 'fill-color': '#cfd5d8', 'fill-outline-color': '#64748b', 'fill-opacity': 0.9 },
    },
    {
      id: 'forecast-local-buildings',
      type: 'fill',
      source: 'local.buildings',
      'source-layer': 'buildings',
      minzoom: 13,
      paint: {
        'fill-color': ['case', ['boolean', ['feature-state', 'selected'], false], '#0f4c81', '#d9dfe4'],
        'fill-outline-color': '#9aa8b4',
        'fill-opacity': 0.85,
      },
    },
    buildWeatherOverlayAnchorLayer(),
    {
      id: 'forecast-nav-aids-point',
      type: 'circle',
      source: 'marine.local-features',
      'source-layer': 'nav_aids',
      minzoom: 11,
      paint: {
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 3, 15, 5],
        'circle-color': [
          'match',
          ['downcase', ['coalesce', ['get', 'color'], '']],
          'red',
          '#c62828',
          'green',
          '#2e7d32',
          '#0f4c81',
        ],
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 1.5,
      },
    },
    ...buildDeduplicatedLocalRoadLabels({ textColor: '#2a3a4a', haloColor: '#ffffff', haloWidth: 1.8 }),
    ...buildPlaceAndNavLabels({ prefix: 'forecast', placeColor: '#1f2f3f', navColor: '#0f4c81', haloColor: '#ffffff', haloWidth: 1.8 }),
  ];
}

function buildNauticalLayers(depthUnit = 'ft') {
  return [
    {
      id: 'nautical-background',
      type: 'background',
      paint: { 'background-color': '#f6f9f9' },
    },
    {
      id: 'nautical-global-ocean',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'ocean',
      maxzoom: 6,
      paint: { 'fill-color': '#edf4f6' },
    },
    {
      id: 'nautical-global-land',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'land',
      maxzoom: 6,
      paint: { 'fill-color': '#e8eae4' },
    },
    {
      id: 'nautical-shoals-fill',
      type: 'fill',
      source: 'basemap.nautical-shoals',
      'source-layer': 'shoals',
      minzoom: 0,
      maxzoom: 10,
      paint: { 'fill-color': '#d2e4eb', 'fill-opacity': 0.85 },
    },
    {
      id: 'nautical-depare-fill',
      type: 'fill',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'depare',
      minzoom: 10,
      paint: {
        'fill-color': [
          'step',
          [
            'case',
            ['==', ['typeof', ['get', 'DRVAL2']], 'number'],
            ['to-number', ['get', 'DRVAL2'], 999],
            ['all', ['==', ['typeof', ['get', 'DRVAL2']], 'string'], ['!=', ['get', 'DRVAL2'], '']],
            ['to-number', ['get', 'DRVAL2'], 999],
            999,
          ],
          '#d2e4eb',
          2,
          '#dfedf2',
          5,
          '#edf4f6',
          10,
          '#f6f9f9',
        ],
      },
    },
    {
      id: 'nautical-drgare-fill',
      type: 'fill',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'drgare',
      minzoom: 10,
      paint: { 'fill-color': '#e4f0f4', 'fill-outline-color': '#6d92a4' },
    },
    {
      id: 'nautical-depcnt-line',
      type: 'line',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'depcnt',
      minzoom: 10,
      paint: { 'line-color': '#8bb0c2', 'line-width': 1 },
    },
    {
      id: 'nautical-sndwav-line',
      type: 'line',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'sndwav',
      minzoom: 11,
      paint: { 'line-color': '#93a6ad', 'line-width': 0.9, 'line-dasharray': [2, 2] },
    },
    {
      id: 'nautical-ne-earth',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'earth',
      paint: { 'fill-color': '#e8eae4', 'fill-outline-color': '#9ca89e' },
    },
    {
      id: 'nautical-eelgrass',
      type: 'fill',
      source: 'marine.local-features',
      'source-layer': 'eelgrass',
      minzoom: 11,
      layout: { visibility: 'none' },
      paint: { 'fill-color': '#6fa88d', 'fill-opacity': 0.35, 'fill-outline-color': '#356a52' },
    },
    {
      id: 'nautical-ne-roads',
      type: 'line',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'roads',
      minzoom: 9,
      maxzoom: 13,
      paint: { 'line-color': '#c7ccc2', 'line-width': 1 },
    },
    {
      id: 'nautical-local-roads',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 12,
      paint: { 'line-color': '#c0c7bd', 'line-width': 1.4 },
    },
    {
      id: 'nautical-coastal-structures',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'coastal_structures',
      minzoom: 11,
      paint: { 'line-color': '#5c6b73', 'line-width': 2.2 },
    },
    {
      id: 'nautical-local-pier',
      type: 'fill',
      source: 'local.roads-pier',
      'source-layer': 'pier',
      minzoom: 11,
      paint: { 'fill-color': '#c6ccc6', 'fill-outline-color': '#495860' },
    },
    {
      id: 'nautical-local-buildings',
      type: 'fill',
      source: 'local.buildings',
      'source-layer': 'buildings',
      minzoom: 13,
      paint: { 'fill-color': '#d2d6ce', 'fill-outline-color': '#8f988d' },
    },
    buildWeatherOverlayAnchorLayer(),
    {
      id: 'nautical-nav-aids-point',
      type: 'circle',
      source: 'marine.local-features',
      'source-layer': 'nav_aids',
      minzoom: 10,
      paint: {
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 10, 3.5, 15, 6],
        'circle-color': [
          'match',
          ['downcase', ['coalesce', ['get', 'color'], '']],
          'red',
          '#c62828',
          'green',
          '#1b7a3d',
          '#9a3412',
        ],
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 1.5,
      },
    },
    {
      id: 'nautical-soundg-label',
      type: 'symbol',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'soundg',
      minzoom: 11,
      filter: ['any', isValidNumericExpr('VALSOU'), isValidNumericExpr('DEPTH')],
      layout: {
        'text-field': depthSoundingTextField(depthUnit),
        'text-font': ['Noto Sans Regular'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 11, 9.5, 14, 11],
        'text-padding': 4,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': '#1d4d66',
        'text-halo-color': '#f6f9f9',
        'text-halo-width': 1.5,
      },
    },
    {
      id: 'nautical-sbdare-label',
      type: 'symbol',
      source: 'basemap.nautical-enc-detail',
      'source-layer': 'sbdare',
      minzoom: 12,
      filter: ['has', 'NATSUR'],
      layout: {
        'text-field': ['get', 'NATSUR'],
        'text-font': ['Noto Sans Regular'],
        'text-size': 9.5,
        'text-padding': 6,
        'text-allow-overlap': false,
        'text-ignore-placement': false,
      },
      paint: {
        'text-color': '#4b6572',
        'text-halo-color': '#f6f9f9',
        'text-halo-width': 1.2,
      },
    },
    ...buildDeduplicatedLocalRoadLabels({ textColor: '#37474f', haloColor: '#f6f9f9', haloWidth: 1.6 }),
    ...buildPlaceAndNavLabels({ prefix: 'nautical', placeColor: '#1f2e3a', navColor: '#7c2d12', haloColor: '#f6f9f9', haloWidth: 1.6 }),
  ];
}

function buildSatelliteLayers({ imageryUnavailable = false } = {}) {
  const rasterOpacity = imageryUnavailable ? 0 : 1;
  const labelColor = imageryUnavailable ? '#1f2f3f' : '#ffffff';
  const haloColor = imageryUnavailable ? '#ffffff' : 'rgba(13, 27, 42, 0.88)';
  return [
    {
      id: 'satellite-background',
      type: 'background',
      paint: { 'background-color': '#dce7ee' },
    },
    // Always-present vector fallback layers underneath direct-access imagery.
    {
      id: 'satellite-fallback-global-land',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'land',
      maxzoom: 6,
      paint: { 'fill-color': '#e7ece8' },
    },
    {
      id: 'satellite-fallback-ne-water',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'water',
      paint: { 'fill-color': '#cfe0eb' },
    },
    {
      id: 'satellite-fallback-ne-earth',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'earth',
      paint: { 'fill-color': '#e7ece8' },
    },
    {
      id: 'satellite-fallback-ne-roads',
      type: 'line',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'roads',
      minzoom: 7,
      maxzoom: 13,
      paint: { 'line-color': '#cbd5dd', 'line-width': 1 },
    },
    {
      id: 'satellite-fallback-local-roads',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 11,
      paint: { 'line-color': '#c7d1d9', 'line-width': 1.5 },
    },
    // Direct-access #200 satellite & aerial imagery layers (zero Town hosting).
    {
      id: 'imagery-gibs-bluemarble',
      type: 'raster',
      source: 'imagery.satellite-gibs-bluemarble',
      minzoom: 0,
      maxzoom: 9,
      paint: { 'raster-opacity': rasterOpacity },
    },
    {
      id: 'imagery-eox-s2cloudless',
      type: 'raster',
      source: 'imagery.satellite-eox-s2cloudless',
      minzoom: 7,
      maxzoom: 15,
      paint: { 'raster-opacity': rasterOpacity },
    },
    {
      id: 'imagery-massgis-2023',
      type: 'raster',
      source: 'imagery.aerial-massgis-2023',
      minzoom: 14,
      maxzoom: 19,
      paint: { 'raster-opacity': rasterOpacity },
    },
    {
      id: 'satellite-local-pier-outline',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'pier',
      minzoom: 13,
      paint: { 'line-color': 'rgba(255, 255, 255, 0.72)', 'line-width': 1.2 },
    },
    {
      id: 'satellite-local-buildings-outline',
      type: 'line',
      source: 'local.buildings',
      'source-layer': 'buildings',
      minzoom: 14,
      paint: { 'line-color': 'rgba(255, 255, 255, 0.48)', 'line-width': 0.8 },
    },
    buildWeatherOverlayAnchorLayer(),
    {
      id: 'satellite-nav-aids-point',
      type: 'circle',
      source: 'marine.local-features',
      'source-layer': 'nav_aids',
      minzoom: 11,
      paint: {
        'circle-radius': 4.5,
        'circle-color': '#fbbf24',
        'circle-stroke-color': '#0f172a',
        'circle-stroke-width': 1.5,
      },
    },
    ...buildDeduplicatedLocalRoadLabels({ textColor: labelColor, haloColor, haloWidth: 2 }),
    ...buildPlaceAndNavLabels({
      prefix: 'satellite',
      placeColor: labelColor,
      navColor: imageryUnavailable ? '#0f4c81' : '#fef08a',
      haloColor,
      haloWidth: 2,
    }),
  ];
}

function buildTerrainLayers({ reliefUnavailable = false } = {}) {
  const reliefOpacity = reliefUnavailable ? 0 : 0.84;
  return [
    {
      id: 'terrain-background',
      type: 'background',
      paint: { 'background-color': '#d3e4ee' },
    },
    {
      id: 'terrain-global-land',
      type: 'fill',
      source: 'basemap.global',
      'source-layer': 'land',
      maxzoom: 6,
      paint: { 'fill-color': '#e7ece3' },
    },
    {
      id: 'terrain-ne-water',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'water',
      paint: { 'fill-color': '#cce0ec' },
    },
    {
      id: 'terrain-ne-earth',
      type: 'fill',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'earth',
      paint: { 'fill-color': '#e7ece3', 'fill-outline-color': '#8fa49a' },
    },
    {
      id: 'terrain-topobathy-hillshade',
      type: 'raster',
      source: 'terrain.topobathy-hillshade',
      minzoom: 10,
      maxzoom: 16,
      paint: { 'raster-opacity': reliefOpacity },
    },
    {
      id: 'terrain-topobathy-dem-hillshade',
      type: 'hillshade',
      source: 'terrain.topobathy-terrarium',
      minzoom: 10,
      maxzoom: 15,
      paint: {
        'hillshade-exaggeration': reliefUnavailable ? 0 : 0.25,
        'hillshade-shadow-color': '#354b58',
        'hillshade-highlight-color': '#ffffff',
      },
    },
    {
      id: 'terrain-ne-roads',
      type: 'line',
      source: 'basemap.protomaps-new-england',
      'source-layer': 'roads',
      minzoom: 8,
      maxzoom: 13,
      paint: { 'line-color': '#b8c3bb', 'line-width': 1 },
    },
    {
      id: 'terrain-local-roads',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'roads',
      minzoom: 11,
      paint: { 'line-color': '#a8b5ac', 'line-width': 1.5 },
    },
    {
      id: 'terrain-coastal-structures',
      type: 'line',
      source: 'local.roads-pier',
      'source-layer': 'coastal_structures',
      minzoom: 12,
      paint: { 'line-color': '#576b74', 'line-width': 2 },
    },
    {
      id: 'terrain-local-pier',
      type: 'fill',
      source: 'local.roads-pier',
      'source-layer': 'pier',
      minzoom: 12,
      paint: { 'fill-color': '#d2d7d2', 'fill-outline-color': '#576b74', 'fill-opacity': 0.9 },
    },
    {
      id: 'terrain-local-buildings',
      type: 'fill',
      source: 'local.buildings',
      'source-layer': 'buildings',
      minzoom: 13,
      paint: { 'fill-color': '#d8ded9', 'fill-outline-color': '#85938a', 'fill-opacity': 0.8 },
    },
    buildWeatherOverlayAnchorLayer(),
    {
      id: 'terrain-nav-aids-point',
      type: 'circle',
      source: 'marine.local-features',
      'source-layer': 'nav_aids',
      minzoom: 11,
      paint: {
        'circle-radius': 4,
        'circle-color': '#0f4c81',
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 1.5,
      },
    },
    ...buildDeduplicatedLocalRoadLabels({ textColor: '#1f332c', haloColor: '#ffffff', haloWidth: 1.8 }),
    ...buildPlaceAndNavLabels({ prefix: 'terrain', placeColor: '#182b24', navColor: '#0f4c81', haloColor: '#ffffff', haloWidth: 1.8 }),
  ];
}

/**
 * Build a valid MapLibre Style Spec v8 document for `forecast`, `nautical`,
 * `satellite`, or `terrain`. Invalid style keys safely fall back to `'forecast'`.
 *
 * @param {string} styleId
 * @param {{ sources?: object, resolver?: object, depthUnit?: 'ft'|'m', imageryUnavailable?: boolean, reliefUnavailable?: boolean, glyphs?: string }} [options]
 * @returns {object}
 */
export function buildStyle(styleId = DEFAULT_STYLE_ID, options = {}) {
  const { id, fallbackApplied } = normalizeStyleId(styleId);
  const allSources = resolveAvailableSources(options);
  const depthUnit = normalizeDepthUnit(options?.depthUnit);
  const imageryUnavailable = Boolean(options?.imageryUnavailable);
  const reliefUnavailable = Boolean(options?.reliefUnavailable);

  let layers;
  if (id === 'nautical') {
    layers = buildNauticalLayers(depthUnit);
  } else if (id === 'satellite') {
    layers = buildSatelliteLayers({ imageryUnavailable });
  } else if (id === 'terrain') {
    layers = buildTerrainLayers({ reliefUnavailable });
  } else {
    layers = buildForecastLayers();
  }

  const sources = pickUsedSources(allSources, layers);
  const meta = getStyleMetadata(id);

  return {
    version: 8,
    name: `Provincetown ${meta.name}`,
    glyphs: options?.glyphs || GLYPHS_URL,
    sources,
    layers,
    metadata: {
      styleId: id,
      label: meta.label,
      attribution: meta.attribution,
      warning: meta.warning,
      warnings: [...meta.warnings],
      disclaimers: [...meta.disclaimers],
      datumNote: meta.datumNote,
      fallbackApplied,
      depthUnit,
      imageryUnavailable,
      reliefUnavailable,
      weatherOverlayAnchor: WEATHER_OVERLAY_ANCHOR_ID,
    },
  };
}

export const createStyle = buildStyle;
export const getStyle = buildStyle;
export const resolveStyle = buildStyle;
export const selectStyle = buildStyle;

/**
 * Toggle Nautical chart sounding labels client-side between feet (`ft`) and
 * meters (`m`) with zero tile refetch.
 */
export function applyDepthUnit(map, unit = 'ft') {
  const normalized = normalizeDepthUnit(unit);
  if (map && typeof map.setLayoutProperty === 'function') {
    if (!map.getLayer || map.getLayer('nautical-soundg-label')) {
      map.setLayoutProperty('nautical-soundg-label', 'text-field', depthSoundingTextField(normalized));
    }
  }
  return normalized;
}
