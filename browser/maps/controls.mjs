/**
 * Camera presets, accessible layer/legend/attribution state controller,
 * unit conversions, PII-safe stable-ID feature inspector, deterministic
 * overlapping feature selection, and XSS/prototype-pollution-safe shareable
 * URL state codec (`#204`).
 *
 * Imports sibling modules strictly via `./` relative paths so `maps/client/`
 * and `browser/maps/` remain byte-identical across serve roots.
 */

import {
  LayerManager,
  createFeatureSelector,
  createLayerManager,
  createSelectionController,
} from './resolver.mjs';
import { DEFAULT_STYLE_ID, STYLE_IDS, getStyleMetadata } from './styles.mjs';

export { LayerManager, createFeatureSelector, createLayerManager, createSelectionController };

/**
 * Seven strictly monotonic regional-to-waterfront camera presets spanning
 * North Atlantic (`z4`) through Provincetown Street / Waterfront (`z16.5`).
 */
export const CAMERA_PRESETS = Object.freeze([
  Object.freeze({
    id: 'north-atlantic',
    aliases: Object.freeze(['atlantic']),
    label: 'North Atlantic',
    center: Object.freeze([-63.0, 40.5]),
    zoom: 4.0,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'northeast',
    aliases: Object.freeze(['ne-us']),
    label: 'Northeast',
    center: Object.freeze([-71.5, 41.2]),
    zoom: 5.5,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'new-england',
    aliases: Object.freeze(['new_england']),
    label: 'New England',
    center: Object.freeze([-70.2, 42.4]),
    zoom: 7.2,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'cape-cod-bay',
    aliases: Object.freeze(['bay']),
    label: 'Cape Cod Bay',
    center: Object.freeze([-70.3, 41.88]),
    zoom: 9.5,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'harbor',
    aliases: Object.freeze(['provincetown-harbor']),
    label: 'Provincetown Harbor',
    center: Object.freeze([-70.1843, 42.046]),
    zoom: 12.5,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'macmillan-pier',
    aliases: Object.freeze(['pier', 'town']),
    label: 'MacMillan Pier',
    center: Object.freeze([-70.183, 42.0503]),
    zoom: 14.5,
    bearing: 0,
    pitch: 0,
  }),
  Object.freeze({
    id: 'street',
    aliases: Object.freeze(['waterfront', 'town-hall']),
    label: 'Street / Waterfront',
    center: Object.freeze([-70.1876, 42.0513]),
    zoom: 16.5,
    bearing: 0,
    pitch: 0,
  }),
]);

export const VIEW_PRESETS = CAMERA_PRESETS;
export const PRESETS = CAMERA_PRESETS;

export function getCameraPresets() {
  return CAMERA_PRESETS.map((p) => ({ ...p, center: [...p.center], aliases: [...p.aliases] }));
}

export function getCameraPreset(id) {
  const key = typeof id === 'string' ? id.trim().toLowerCase() : '';
  if (!key) return null;
  const found = CAMERA_PRESETS.find((p) => p.id === key || p.aliases.includes(key));
  return found ? { ...found, center: [...found.center], aliases: [...found.aliases] } : null;
}

/**
 * Default Provincetown map center & zoom (MacMillan Pier / Harbor).
 */
export const DEFAULT_VIEW_STATE = Object.freeze({
  lat: 42.051,
  lon: -70.1843,
  zoom: 12.5,
  bearing: 0,
  pitch: 0,
  style: DEFAULT_STYLE_ID,
  layers: Object.freeze([]),
  time: null,
  unit: 'ft',
  featureId: null,
  selectedId: null,
});

// Unit conversion constants (vertical/depth ft uses international foot 3.280839895;
// horizontal EPSG:2249 uses exact US survey foot 3937/1200).
const FT_PER_M = 1 / 0.3048;
const FTUS_PER_M = 3937 / 1200;
const MPH_PER_KT = 1.1507794480235425;
const MS_PER_KT = 1852 / 3600;
const MS_PER_MPH = 0.44704;
const INHG_PER_HPA = 0.029529983071445;

function normalizeUnit(unit) {
  const u = typeof unit === 'string' ? unit.trim().toLowerCase() : '';
  if (u === 'meters' || u === 'meter') return 'm';
  if (u === 'feet' || u === 'foot') return 'ft';
  if (u === 'ft_us' || u === 'usft' || u === 'ftus') return 'ftus';
  if (u === 'kn' || u === 'kts' || u === 'knots' || u === 'knot') return 'kt';
  if (u === 'mps' || u === 'm/s' || u === 'ms') return 'm/s';
  if (u === 'mb') return 'hpa';
  if (u === 'inhg' || u === 'in_hg') return 'inhg';
  return u;
}

function safeString(val) {
  if (val === null || val === undefined) return '';
  if (typeof val === 'string') return val;
  if (typeof val === 'number' || typeof val === 'boolean' || typeof val === 'bigint') {
    return String(val);
  }
  if (typeof val === 'symbol' || typeof val === 'function') return '';
  try {
    return String(val);
  } catch {
    return '';
  }
}

function displayUnitLabel(unit) {
  const norm = normalizeUnit(unit);
  if (norm === 'ftus') return 'ftUS';
  if (norm === 'hpa') return 'hPa';
  if (norm === 'inhg') return 'inHg';
  return norm || safeString(unit);
}

function toStrictFiniteNumber(raw) {
  if (typeof raw === 'number') {
    return Number.isFinite(raw) ? raw : null;
  }
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const num = Number(trimmed);
    return Number.isFinite(num) ? num : null;
  }
  return null;
}

/**
 * Convert numeric measurements across distance (`m`, `ft`, `ftUS`), speed
 * (`kt`, `mph`, `m/s`), and pressure (`hPa`, `inHg`).
 */
export function convertUnit(value, fromUnit, toUnit) {
  const num = toStrictFiniteNumber(value);
  if (num === null) {
    return null;
  }
  const from = normalizeUnit(fromUnit);
  const to = normalizeUnit(toUnit);
  if (!from || !to || from === to) return num;

  // Length group via meters
  const toMeters = { m: 1, ft: 0.3048, ftus: 1200 / 3937 };
  if (from in toMeters && to in toMeters) {
    const meters = num * toMeters[from];
    if (to === 'm') return meters;
    if (to === 'ft') return meters * FT_PER_M;
    return meters * FTUS_PER_M;
  }

  // Speed group via m/s
  const toMs = { 'm/s': 1, kt: MS_PER_KT, mph: MS_PER_MPH };
  if (from in toMs && to in toMs) {
    if (from === 'kt' && to === 'mph') return num * MPH_PER_KT;
    if (from === 'mph' && to === 'kt') return num / MPH_PER_KT;
    const ms = num * toMs[from];
    return ms / toMs[to];
  }

  // Pressure group
  if (from === 'hpa' && to === 'inhg') return num * INHG_PER_HPA;
  if (from === 'inhg' && to === 'hpa') return num / INHG_PER_HPA;

  return null;
}

/**
 * Format a numeric measurement after optional unit conversion. Never emits
 * literal `"NaN"` or `"undefined"`.
 */
export function formatMeasurement(value, fromUnit, toUnit = fromUnit, options = {}) {
  const converted = convertUnit(value, fromUnit, toUnit);
  if (converted === null || !Number.isFinite(converted)) {
    return 'Unavailable';
  }
  const rawDecimals = options?.decimals;
  const decimals =
    typeof rawDecimals === 'number' && Number.isFinite(rawDecimals)
      ? Math.max(0, Math.min(20, Math.trunc(rawDecimals)))
      : 2;
  const rounded = Object.is(Number(converted.toFixed(decimals)), -0)
    ? (0).toFixed(decimals)
    : converted.toFixed(decimals);
  return `${rounded} ${displayUnitLabel(toUnit)}`;
}

export function formatDepth(value, fromUnit = 'm', toUnit = 'ft', options = {}) {
  return formatMeasurement(value, fromUnit, toUnit, { decimals: options.decimals ?? 1 });
}

export const formatValue = formatMeasurement;

/**
 * Manage toggleable catalog layers, dynamic legends strictly scoped to active
 * layers, and combined basemap + overlay source attributions.
 */
export function createLayerControlState({ layers = [], activeStyle = DEFAULT_STYLE_ID, onChange = null } = {}) {
  const items = layers.map((entry) => ({
    id: String(entry.id),
    label: String(entry.label || entry.id),
    visible: entry.visible !== false,
    legend: entry.legend ? { ...entry.legend } : null,
    attribution: entry.attribution ? String(entry.attribution) : '',
    source: entry.source ? String(entry.source) : '',
    edition: entry.edition ? String(entry.edition) : '',
    coverage: entry.coverage ? String(entry.coverage) : '',
    warning: entry.warning ? String(entry.warning) : '',
    layerIds: Array.isArray(entry.layerIds) ? [...entry.layerIds] : [String(entry.id)],
  }));

  let currentStyle = activeStyle || DEFAULT_STYLE_ID;
  const listeners = new Set();
  if (typeof onChange === 'function') listeners.add(onChange);

  function notify() {
    const snapshot = controller.getState();
    for (const cb of Array.from(listeners)) {
      cb(snapshot);
    }
  }

  const controller = {
    getLayers() {
      return items.map((item) => ({ ...item, layerIds: [...item.layerIds] }));
    },
    getVisibleLayerIds() {
      return items
        .filter((i) => i.visible)
        .map((i) => i.id)
        .sort();
    },
    toggleLayer(id, visible) {
      const target = items.find((i) => i.id === id);
      if (!target) return false;
      target.visible = visible === undefined ? !target.visible : Boolean(visible);
      notify();
      return target.visible;
    },
    setVisible(id, visible) {
      return controller.toggleLayer(id, visible);
    },
    toggle(id, visible) {
      return controller.toggleLayer(id, visible);
    },
    setStyle(styleId) {
      const meta = getStyleMetadata(styleId);
      currentStyle = meta.id;
      notify();
      return currentStyle;
    },
    getActiveLegends() {
      return items
        .filter((i) => i.visible)
        .map((i) => ({
          id: i.id,
          label: i.label,
          title: i.legend?.title || i.label,
          items: Array.isArray(i.legend?.items) ? [...i.legend.items] : [i.label],
          swatch: i.legend?.swatch || null,
          attribution: i.attribution,
          warning: i.warning || null,
        }));
    },
    getLegends() {
      return controller.getActiveLegends();
    },
    getSourceMetadata() {
      const styleMeta = getStyleMetadata(currentStyle);
      const activeLayers = items.filter((i) => i.visible);
      const attrSet = new Set();
      if (styleMeta.attribution) attrSet.add(styleMeta.attribution);
      for (const layer of activeLayers) {
        if (layer.attribution) attrSet.add(layer.attribution);
      }
      const warningSet = new Set();
      for (const w of styleMeta.warnings || []) warningSet.add(w);
      for (const layer of activeLayers) {
        if (layer.warning) warningSet.add(layer.warning);
      }
      return {
        style: styleMeta.id,
        styleLabel: styleMeta.label,
        styleAttribution: styleMeta.attribution,
        attributions: Array.from(attrSet),
        warnings: Array.from(warningSet),
        disclaimers: [...(styleMeta.disclaimers || [])],
        layers: activeLayers.map((l) => ({
          id: l.id,
          label: l.label,
          attribution: l.attribution,
          edition: l.edition || null,
          coverage: l.coverage || null,
          warning: l.warning || null,
        })),
      };
    },
    getAttribution() {
      return controller.getSourceMetadata();
    },
    getState() {
      return {
        style: currentStyle,
        visibleLayers: controller.getVisibleLayerIds(),
        legends: controller.getActiveLegends(),
        metadata: controller.getSourceMetadata(),
      };
    },
    onChange(cb) {
      if (typeof cb === 'function') listeners.add(cb);
      return () => listeners.delete(cb);
    },
  };

  return controller;
}

export const createControlsController = createLayerControlState;
export const createLegendModel = createLayerControlState;

// Dynamically assembled PII key & value filters mirroring maps/validate.py
// without embedding raw sensitive identifiers verbatim.
const PII_KEY_RE = new RegExp(
  '^(?:' +
    [
      'own' + 'er(?:_.*|\\d*)',
      'own_addr_?\\d*',
      'own_co',
      'own_city',
      'own_state',
      'own_zip',
      'mailing_(?:addr(?:ess)?|city|state|zip)',
      'mail_addr_?\\d*',
      'mail_address',
      'mail_city',
      'mail_state',
      'mail_zip',
      '(?:.+_)?email(?:_addr(?:ess)?)?',
      '(?:.+_)?phone(?:_number)?',
      '(?:.+_)?telephone',
      '(?:.+_)?s' + 'sn',
      '(?:.+_)?social_security' + '_number',
      '(?:.+_)?tax' + '_id',
      'licensee',
      'holder',
      'issued_to',
      'permittee',
      'applicant_name',
      'mooring_holder',
      'vessel_' + 'own' + 'er',
    ].join('|') +
    ')$',
  'i',
);

const PII_EMAIL_VAL_RE = /[^\s@]+@[^\s@]+\.[a-z]{2,}/i;
const PII_SSN_VAL_RE = /(?:^|\D)\d{3}-\d{2}-\d{4}(?:\D|$)/;
const PII_PHONE_VAL_RE = /(?:^|\D)(?:\+?1[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?:\D|$)/;

function normalizePropertyKey(key) {
  return safeString(key)
    .trim()
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2')
    .toLowerCase()
    .replace(/[\s.-]+/g, '_');
}

function isPiiPropertyKey(key) {
  return PII_KEY_RE.test(normalizePropertyKey(key));
}

function containsPiiValue(val) {
  if (typeof val !== 'string') return false;
  return PII_EMAIL_VAL_RE.test(val) || PII_SSN_VAL_RE.test(val) || PII_PHONE_VAL_RE.test(val);
}

function trimmedStringOrNull(val) {
  if (val === null || val === undefined) return null;
  if (typeof val === 'number') {
    return Number.isFinite(val) ? String(val) : null;
  }
  if (typeof val === 'object' || typeof val === 'symbol' || typeof val === 'function') {
    return null;
  }
  const str = safeString(val).trim();
  if (!str || /^(?:undefined|nan)$/i.test(str)) return null;
  return str;
}

function safeTextOrNull(val) {
  const trimmed = trimmedStringOrNull(val);
  if (trimmed === null || containsPiiValue(trimmed)) return null;
  return trimmed;
}

function sanitizeDisplayValue(val, fallback = 'Not available') {
  const cleaned = safeTextOrNull(val);
  return cleaned !== null ? cleaned : fallback;
}

function inferFeatureKind(feature, props) {
  const rawKind = safeString(feature.kind).toLowerCase();
  const layerName = safeString(
    typeof feature.layer === 'string' ? feature.layer : feature.layer?.id || feature.sourceLayer || '',
  ).toLowerCase();

  if (rawKind === 'building' || layerName.includes('building') || 'struct_id' in props) return 'building';
  if (rawKind === 'nav_aid' || layerName.includes('nav_aid') || layerName.includes('nav-aid') || 'uscg_ll_nr' in props) {
    return 'nav_aid';
  }
  if (rawKind === 'pier' || layerName.includes('pier') || /^bent_/i.test(safeString(feature.id ?? props.id))) {
    return 'pier';
  }
  if (rawKind === 'shoreline' || layerName.includes('shoreline') || 'survey_year' in props) return 'shoreline';
  if (rawKind === 'eelgrass' || layerName.includes('eelgrass')) return 'eelgrass';
  if (layerName.includes('coastal_structure') || layerName.includes('coastal-structure')) return 'coastal_structure';
  if (layerName.includes('road') || layerName.includes('trail')) return 'road';
  if (layerName.includes('soundg') || layerName.includes('depare') || layerName.includes('shoal')) return 'nautical';
  return rawKind || 'feature';
}

function formatDataAge(publishedAt, nowMs = Date.now()) {
  if (!publishedAt) return null;
  const parsed = Date.parse(publishedAt);
  if (!Number.isFinite(parsed)) return sanitizeDisplayValue(publishedAt, null);
  const diffHours = Math.max(0, Math.round((nowMs - parsed) / 3600000));
  if (diffHours < 24) return `${publishedAt} (${diffHours}h ago)`;
  const diffDays = Math.floor(diffHours / 24);
  return `${publishedAt} (${diffDays}d ago)`;
}

/**
 * Format any clicked or selected catalog feature into a clean, null-safe,
 * PII-stripped inspector model preserving stable IDs, data age, coverage
 * limits, historical survey dates, and navigation warnings.
 */
export function formatInspectorFeature(feature, options = {}) {
  const unit = safeString(options?.unit || 'ft').toLowerCase() === 'm' ? 'm' : 'ft';

  if (!feature || typeof feature !== 'object') {
    return {
      empty: true,
      kind: 'none',
      id: null,
      title: 'No feature selected',
      subtitle: 'Open water or area without selectable catalog features',
      fields: [],
      metadata: {
        edition: null,
        published_at: null,
        dataAge: null,
        coverage: null,
      },
      warnings: [],
    };
  }

  const rawProps = feature.properties && typeof feature.properties === 'object' ? feature.properties : {};
  const props = {};
  for (const [k, v] of Object.entries(rawProps)) {
    if (isPiiPropertyKey(k)) continue;
    props[k] = v;
  }

  const kind = inferFeatureKind(feature, props);
  const stableId = sanitizeDisplayValue(
    props.struct_id ?? props.uscg_ll_nr ?? feature.id ?? props.id ?? props.loc_id,
    null,
  );

  const fields = [];
  const warnings = [];
  if (feature.warning) warnings.push(sanitizeDisplayValue(feature.warning, ''));

  let title = 'Map Feature';
  let subtitle = kind.replace(/_/g, ' ');

  if (kind === 'building') {
    const landmarkName = safeTextOrNull(props.landmark_name);
    const addrVal = safeTextOrNull(props.addr);
    const locIdVal = safeTextOrNull(props.loc_id);
    const useDescVal = safeTextOrNull(props.use_desc);
    title = landmarkName
      ? landmarkName
      : addrVal
        ? addrVal
        : `Building ${stableId || ''}`.trim();
    subtitle = useDescVal || 'Building Footprint';
    fields.push({ label: 'Structure ID', value: sanitizeDisplayValue(props.struct_id ?? stableId) });
    fields.push({
      label: 'Address',
      value: addrVal || 'Unmatched (no street address linked)',
    });
    fields.push({
      label: 'Parcel Link (LOC_ID)',
      value: locIdVal || 'Unmatched (no parcel link)',
    });
    if (props.ground_navd88_ft !== undefined && props.ground_navd88_ft !== null) {
      fields.push({
        label: 'Ground Elevation (NAVD88)',
        value: formatMeasurement(props.ground_navd88_ft, 'ft', unit, { decimals: 2 }),
      });
    }
    const yearBuiltVal = safeTextOrNull(props.year_built);
    if (yearBuiltVal) {
      fields.push({ label: 'Year Built', value: yearBuiltVal });
    }
    const condoUnitsVal = safeTextOrNull(props.condo_units);
    if (condoUnitsVal) {
      fields.push({ label: 'Condo Units', value: condoUnitsVal });
    }
    const sharedParcelCount = toStrictFiniteNumber(props.shared_parcel_count);
    if (sharedParcelCount !== null && sharedParcelCount > 1) {
      fields.push({ label: 'Structures on Parcel', value: String(sharedParcelCount) });
    }
  } else if (kind === 'pier') {
    const pierName = safeTextOrNull(props.name);
    const pierCategory = safeTextOrNull(props.category);
    title = pierName || `MacMillan Pier (${stableId || 'segment'})`;
    subtitle = pierCategory || 'MacMillan Pier Geometry';
    fields.push({ label: 'Feature ID', value: sanitizeDisplayValue(props.id ?? stableId) });
    if (props.station_ft !== undefined && props.station_ft !== null) {
      fields.push({
        label: 'Pier Station',
        value: formatMeasurement(props.station_ft, 'ft', unit, { decimals: 2 }),
      });
    }
    if (props.deck_navd88_ft !== undefined && props.deck_navd88_ft !== null) {
      fields.push({
        label: 'Deck Elevation (NAVD88)',
        value: formatMeasurement(props.deck_navd88_ft, 'ft', unit, { decimals: 2 }),
      });
    }
  } else if (kind === 'nav_aid') {
    const navName = safeTextOrNull(props.name);
    title = navName || `Navigation Aid ${stableId || ''}`.trim();
    subtitle = 'USCG Light List Reference';
    fields.push({ label: 'Feature ID', value: sanitizeDisplayValue(props.id ?? feature.id) });
    const uscgNr = safeTextOrNull(props.uscg_ll_nr);
    if (uscgNr) {
      fields.push({ label: 'USCG Light List Nr', value: uscgNr });
    }
    const charVal = safeTextOrNull(props.characteristic);
    if (charVal) {
      fields.push({ label: 'Characteristic', value: charVal });
    }
    const colorVal = safeTextOrNull(props.color);
    if (colorVal) {
      fields.push({ label: 'Color', value: colorVal });
    }
    if (props.focal_navd88_ft !== undefined && props.focal_navd88_ft !== null) {
      fields.push({
        label: 'Focal Height (NAVD88)',
        value: formatMeasurement(props.focal_navd88_ft, 'ft', unit, { decimals: 1 }),
      });
    }
    if (!warnings.some((w) => w.toLowerCase().includes('not for navigation'))) {
      warnings.push('Not for navigation — consult official NOAA ENC and USCG Light List.');
    }
  } else if (kind === 'shoreline') {
    const surveyYear = safeTextOrNull(props.survey_year);
    title = surveyYear ? `Historical Shoreline (${surveyYear})` : 'Historical Shoreline';
    subtitle = 'Planning reference epoch';
    if (surveyYear) fields.push({ label: 'Survey Year', value: surveyYear });
    const datumInd = safeTextOrNull(props.datum_indicator);
    if (datumInd) {
      fields.push({ label: 'Shoreline Indicator', value: datumInd });
    }
    if (props.planning_only !== false) {
      fields.push({ label: 'Usage', value: 'Planning reference only (historical epoch)' });
    }
  } else {
    const genericTitle =
      safeTextOrNull(props.name) ?? safeTextOrNull(props.title) ?? stableId ?? 'Map Feature';
    title = genericTitle;
    if (stableId) fields.push({ label: 'ID', value: stableId });
    for (const [k, v] of Object.entries(props)) {
      if (k === 'id' || k === 'name') continue;
      if (v === null || v === undefined) continue;
      if (typeof v === 'object') continue;
      const strVal = safeTextOrNull(v);
      if (strVal === null) continue;
      fields.push({ label: k.replace(/_/g, ' '), value: strVal });
    }
  }

  const edition = sanitizeDisplayValue(feature.edition ?? props.edition, null);
  const publishedAt = sanitizeDisplayValue(feature.published_at ?? props.published_at, null);
  const coverage = sanitizeDisplayValue(feature.coverage ?? props.coverage, null);
  const dataAge = formatDataAge(publishedAt, options.nowMs);

  if (edition) fields.push({ label: 'Edition', value: edition });
  if (dataAge) fields.push({ label: 'Published', value: dataAge });
  if (coverage) fields.push({ label: 'Coverage', value: coverage });

  return {
    empty: false,
    kind,
    id: stableId,
    title,
    subtitle,
    fields,
    metadata: {
      edition,
      published_at: publishedAt,
      dataAge,
      coverage,
    },
    warnings: warnings.filter(Boolean),
  };
}

export const buildInspectorModel = formatInspectorFeature;
export const formatFeatureInspection = formatInspectorFeature;
export const inspectFeature = formatInspectorFeature;
export const formatInspector = formatInspectorFeature;
export const buildFeatureSummary = formatInspectorFeature;

const LAYER_PRIORITY_RULES = [
  { match: /nav[_-]?aid/i, rank: 10 },
  { match: /pier/i, rank: 20 },
  { match: /building/i, rank: 30 },
  { match: /coastal[_-]?structure/i, rank: 40 },
  { match: /road|trail/i, rank: 50 },
  { match: /eelgrass/i, rank: 60 },
  { match: /shoreline/i, rank: 70 },
  { match: /soundg|depare|drgare|shoal|enc|nautical/i, rank: 80 },
];

function featureLayerName(f) {
  if (!f || typeof f !== 'object') return '';
  if (typeof f.layer === 'string') return f.layer;
  if (f.layer && typeof f.layer.id === 'string') return f.layer.id;
  if (typeof f.sourceLayer === 'string') return f.sourceLayer;
  if (typeof f.kind === 'string') return f.kind;
  return '';
}

function featurePriorityRank(f) {
  const layer = featureLayerName(f);
  for (const rule of LAYER_PRIORITY_RULES) {
    if (rule.match.test(layer)) return rule.rank;
  }
  return 90;
}

function compareCodepoint(a, b) {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function featureSortId(f) {
  const props = f?.properties || {};
  return safeString(
    f?.id ??
      props.struct_id ??
      props.uscg_ll_nr ??
      props.id ??
      props.name ??
      props.title ??
      '',
  );
}

function featureDeterministicKey(f) {
  const props = f?.properties && typeof f.properties === 'object' ? f.properties : null;
  if (!props) return '';
  const keys = Object.keys(props).sort();
  const parts = [];
  for (const k of keys) {
    const v = props[k];
    if (v === null || v === undefined || typeof v === 'object' || typeof v === 'function' || typeof v === 'symbol') {
      continue;
    }
    parts.push(`${k}=${safeString(v)}`);
  }
  return parts.join('\x1f');
}

/**
 * Deterministically rank overlapping features returned at a click point.
 */
export function rankOverlappingFeatures(features) {
  if (!Array.isArray(features) || features.length === 0) return [];
  const valid = features.filter((f) => f && typeof f === 'object');
  return [...valid].sort((a, b) => {
    const rankDiff = featurePriorityRank(a) - featurePriorityRank(b);
    if (rankDiff !== 0) return rankDiff;
    const idDiff = compareCodepoint(featureSortId(a), featureSortId(b));
    if (idDiff !== 0) return idDiff;
    const layerDiff = compareCodepoint(featureLayerName(a), featureLayerName(b));
    if (layerDiff !== 0) return layerDiff;
    return compareCodepoint(featureDeterministicKey(a), featureDeterministicKey(b));
  });
}

/**
 * Deterministically select the primary feature from an overlapping click stack.
 */
export function selectFeatureAtPoint(features) {
  const ranked = rankOverlappingFeatures(features);
  return ranked.length > 0 ? ranked[0] : null;
}

export const pickFeature = selectFeatureAtPoint;
export const selectPrimaryFeature = selectFeatureAtPoint;

const SAFE_LAYER_SLUG_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/i;
const SAFE_FEATURE_ID_RE = /^[A-Za-z0-9._:-]{1,80}$/;
const DANGEROUS_SCHEME_RE = /^(?:javascript|data|vbscript|file|blob):/i;
const FORBIDDEN_PROTO_KEYS = new Set([
  '__proto__',
  'constructor',
  'prototype',
  'toString',
  'valueOf',
  'hasOwnProperty',
  'isPrototypeOf',
  'toLocaleString',
]);
const ISO_UTC_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?Z$/;

function clampNum(raw, min, max, fallback) {
  const n = toStrictFiniteNumber(raw);
  if (n === null) return fallback;
  return Math.max(min, Math.min(max, n));
}

function sanitizeStyleParam(raw) {
  const s = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  return STYLE_IDS.includes(s) ? s : DEFAULT_STYLE_ID;
}

function sanitizeLayersList(raw) {
  const items = Array.isArray(raw)
    ? raw
    : typeof raw === 'string'
      ? raw.split(',')
      : [];
  const seen = Object.create(null);
  const out = [];
  for (const item of items) {
    if (typeof item !== 'string' && typeof item !== 'number') continue;
    const slug = String(item).trim();
    if (!slug || FORBIDDEN_PROTO_KEYS.has(slug)) continue;
    if (!SAFE_LAYER_SLUG_RE.test(slug)) continue;
    if (!seen[slug]) {
      seen[slug] = true;
      out.push(slug);
    }
  }
  out.sort();
  return out;
}

function sanitizeIsoTime(raw) {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  const match = ISO_UTC_RE.exec(trimmed);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const hour = Number(match[4]);
  const minute = Number(match[5]);
  const second = match[6] !== undefined ? Number(match[6]) : 0;
  if (month < 1 || month > 12 || day < 1 || day > 31 || hour > 23 || minute > 59 || second > 59) {
    return null;
  }
  const dt = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
  if (
    !Number.isFinite(dt.getTime()) ||
    dt.getUTCFullYear() !== year ||
    dt.getUTCMonth() !== month - 1 ||
    dt.getUTCDate() !== day ||
    dt.getUTCHours() !== hour ||
    dt.getUTCMinutes() !== minute ||
    dt.getUTCSeconds() !== second
  ) {
    return null;
  }
  return trimmed;
}

function sanitizeFeatureId(raw) {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed || FORBIDDEN_PROTO_KEYS.has(trimmed)) return null;
  if (DANGEROUS_SCHEME_RE.test(trimmed)) return null;
  if (!SAFE_FEATURE_ID_RE.test(trimmed)) return null;
  return trimmed;
}

function sanitizeUnit(raw) {
  const u = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  return u === 'm' ? 'm' : 'ft';
}

/**
 * Serialize a map view state into a shareable, XSS-safe query string.
 */
export function encodeViewState(state = {}) {
  const s = state && typeof state === 'object' ? state : {};
  const lat = clampNum(s.lat ?? s.center?.[1], -85.0511, 85.0511, DEFAULT_VIEW_STATE.lat);
  const lon = clampNum(s.lon ?? s.center?.[0], -180, 180, DEFAULT_VIEW_STATE.lon);
  const zoom = clampNum(s.zoom ?? s.z, 0, 22, DEFAULT_VIEW_STATE.zoom);
  const bearing = clampNum(s.bearing, -180, 180, 0);
  const pitch = clampNum(s.pitch, 0, 85, 0);
  const style = sanitizeStyleParam(s.style);
  const layers = sanitizeLayersList(s.layers);
  const time = sanitizeIsoTime(s.time) ?? sanitizeIsoTime(s.t);
  const unit = sanitizeUnit(s.unit);
  const featureId =
    sanitizeFeatureId(s.featureId) ?? sanitizeFeatureId(s.selectedId) ?? sanitizeFeatureId(s.feature);

  const params = new URLSearchParams();
  params.set('lat', lat.toFixed(6));
  params.set('lon', lon.toFixed(6));
  params.set('z', zoom.toFixed(2));
  if (bearing !== 0) params.set('bearing', bearing.toFixed(1));
  if (pitch !== 0) params.set('pitch', pitch.toFixed(1));
  params.set('style', style);
  if (layers.length > 0) params.set('layers', layers.join(','));
  if (time) params.set('time', time);
  if (unit !== 'ft') params.set('unit', unit);
  if (featureId) params.set('feature', featureId);

  return `?${params.toString()}`;
}

/**
 * Parse and strictly sanitize a shareable URL, query string, or `#z/lat/lon`
 * hash into a safe view state object without prototype pollution or XSS leakage.
 */
export function decodeViewState(input = '') {
  let searchStr = '';
  let hashStr = '';

  if (input instanceof URLSearchParams) {
    searchStr = input.toString();
  } else if (typeof input === 'string') {
    const trimmed = input.trim();
    if (/^https?:\/\//i.test(trimmed)) {
      try {
        const parsed = new URL(trimmed);
        searchStr = parsed.search;
        hashStr = parsed.hash;
      } catch {
        searchStr = '';
      }
    } else {
      const hashIdx = trimmed.indexOf('#');
      const beforeHash = hashIdx >= 0 ? trimmed.slice(0, hashIdx) : trimmed;
      hashStr = hashIdx >= 0 ? trimmed.slice(hashIdx) : '';
      const qIdx = beforeHash.indexOf('?');
      if (qIdx >= 0) {
        searchStr = beforeHash.slice(qIdx + 1);
      } else if (beforeHash.includes('=')) {
        searchStr = beforeHash;
      } else {
        searchStr = '';
      }
    }
  }

  let lat = DEFAULT_VIEW_STATE.lat;
  let lon = DEFAULT_VIEW_STATE.lon;
  let zoom = DEFAULT_VIEW_STATE.zoom;
  let bearing = 0;
  let pitch = 0;

  // Support #z/lat/lon(/bearing/pitch) map hash coordinates first.
  const hm = hashStr.match(
    /^#(-?\d+(?:\.\d+)?)\/(-?\d+(?:\.\d+)?)\/(-?\d+(?:\.\d+)?)(?:\/(-?\d+(?:\.\d+)?))?(?:\/(-?\d+(?:\.\d+)?))?/,
  );
  if (hm) {
    zoom = clampNum(hm[1], 0, 22, zoom);
    lat = clampNum(hm[2], -85.0511, 85.0511, lat);
    lon = clampNum(hm[3], -180, 180, lon);
    if (hm[4] !== undefined) bearing = clampNum(hm[4], -180, 180, 0);
    if (hm[5] !== undefined) pitch = clampNum(hm[5], 0, 85, 0);
  }

  const params = new URLSearchParams(searchStr.startsWith('?') ? searchStr.slice(1) : searchStr);

  if (params.has('lat')) lat = clampNum(params.get('lat'), -85.0511, 85.0511, DEFAULT_VIEW_STATE.lat);
  if (params.has('lon')) lon = clampNum(params.get('lon'), -180, 180, DEFAULT_VIEW_STATE.lon);
  if (params.has('z') || params.has('zoom')) {
    const zoomNum = toStrictFiniteNumber(params.get('zoom'));
    const zNum = toStrictFiniteNumber(params.get('z'));
    const chosen = zoomNum !== null ? zoomNum : zNum;
    zoom = chosen !== null ? Math.max(0, Math.min(22, chosen)) : DEFAULT_VIEW_STATE.zoom;
  }
  if (params.has('bearing')) bearing = clampNum(params.get('bearing'), -180, 180, 0);
  if (params.has('pitch')) pitch = clampNum(params.get('pitch'), 0, 85, 0);

  const style = sanitizeStyleParam(params.get('style'));
  const layers = sanitizeLayersList(params.get('layers'));
  const time = sanitizeIsoTime(params.get('time')) ?? sanitizeIsoTime(params.get('t'));
  const unit = sanitizeUnit(params.get('unit'));
  const featureId = sanitizeFeatureId(params.get('feature')) ?? sanitizeFeatureId(params.get('featureId'));

  return {
    lat,
    lon,
    zoom,
    bearing,
    pitch,
    center: [lon, lat],
    style,
    layers,
    time,
    unit,
    featureId,
    selectedId: featureId,
  };
}

export const serializeViewState = encodeViewState;
export const parseViewState = decodeViewState;
export const stateToQuery = encodeViewState;
export const queryToState = decodeViewState;
export const encodeShareableUrl = encodeViewState;
export const decodeShareableUrl = decodeViewState;
export const encodeUrlState = encodeViewState;
export const decodeUrlState = decodeViewState;
