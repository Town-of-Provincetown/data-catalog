/**
 * WeatherLink station profile, unit conversion, field projection, and #138 envelope mapping.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  assertLiveSafe,
  davisEpochToUtc,
  davisIntervalToWindow,
  filterPermittedFields,
  validateObservation,
} from '../../observations/contract.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
export const FIELD_DICTIONARY = JSON.parse(
  fs.readFileSync(path.join(__dirname, 'fields.json'), 'utf8')
);

export const MPH_TO_KT = FIELD_DICTIONARY.conversions.mph_to_kt;
export const INHG_TO_HPA = FIELD_DICTIONARY.conversions.inhg_to_hpa;
export const PUBLIC_FIELDS = Object.freeze(
  Object.entries(FIELD_DICTIONARY.fields)
    .filter(([, meta]) => meta.access_tier === 'public')
    .map(([name]) => name)
);
export const STAFF_ONLY_FIELDS = Object.freeze(
  Object.entries(FIELD_DICTIONARY.fields)
    .filter(([, meta]) => meta.access_tier === 'staff_only')
    .map(([name]) => name)
);
export const RESTRICTED_FIELDS = Object.freeze(
  Object.entries(FIELD_DICTIONARY.fields)
    .filter(([, meta]) => meta.access_tier === 'restricted')
    .map(([name]) => name)
);

export function mphToKnots(mph) {
  if (mph === null || mph === undefined) return null;
  if (!Number.isFinite(mph)) throw new Error(`Invalid wind speed mph: ${String(mph)}`);
  return Number((mph * MPH_TO_KT).toFixed(3));
}

export function inhgToHpa(inhg) {
  if (inhg === null || inhg === undefined) return null;
  if (!Number.isFinite(inhg)) throw new Error(`Invalid pressure inHg: ${String(inhg)}`);
  return Number((inhg * INHG_TO_HPA).toFixed(2));
}

export function rainClicksToInches(clicks, rainSizeCode = 1) {
  if (clicks === null || clicks === undefined) return null;
  if (!Number.isFinite(clicks) || clicks < 0) {
    throw new Error(`Invalid rain clicks: ${String(clicks)}`);
  }
  const perClick = FIELD_DICTIONARY.conversions.rain_size_units_in[String(rainSizeCode)];
  if (!perClick) {
    throw new Error(`Unsupported rain_size code: ${String(rainSizeCode)}`);
  }
  return Number((clicks * perClick).toFixed(4));
}

// Solar and UV sensors are optional equipment. Their absence does not make a reading partial.
const OPTIONAL_OUTDOOR_FIELDS = new Set(['solar_wm2', 'uv_index']);

export function outdoorQuality(values) {
  const required = Object.entries(values).filter(([field]) => !OPTIONAL_OUTDOOR_FIELDS.has(field));
  const present = required.filter(([, value]) => value !== null).length;
  if (present === required.length) return 'ok';
  return present > 0 ? 'partial' : 'missing';
}

export function normalizeWindDeg(deg) {
  if (deg === null || deg === undefined) return null;
  if (!Number.isFinite(deg) || deg < 0 || deg > 360) {
    throw new Error(`Invalid wind direction deg: ${String(deg)}`);
  }
  const norm = ((deg % 360) + 360) % 360;
  return Number(norm.toFixed(1));
}

export function validateFieldValues(values) {
  for (const [field, val] of Object.entries(values || {})) {
    const spec = FIELD_DICTIONARY.fields[field];
    if (!spec) {
      throw new Error(`Unknown WeatherLink field: ${field}`);
    }
    if (val === null) {
      if (!spec.nullable) throw new Error(`Non-nullable field is null: ${field}`);
      continue;
    }
    if (typeof val === 'number') {
      if (!Number.isFinite(val)) throw new Error(`Non-finite value for ${field}`);
      if (spec.min !== null && val < spec.min) {
        throw new Error(`${field}=${val} below min ${spec.min}`);
      }
      if (spec.max !== null && val > spec.max) {
        throw new Error(`${field}=${val} above max ${spec.max}`);
      }
    }
  }
}

export function projectByAccessTier(row, tier = 'public') {
  const allowed =
    tier === 'public'
      ? PUBLIC_FIELDS
      : tier === 'staff'
        ? [...PUBLIC_FIELDS, ...STAFF_ONLY_FIELDS]
        : null;
  if (allowed === null) {
    throw new Error(`Unsupported access tier for projection: ${tier}`);
  }
  return filterPermittedFields(row, allowed);
}

export function buildWeatherlinkObservation({
  station = 'harbor-weather',
  sensor = 'outdoor',
  kind = 'current',
  observedAt = null,
  davisTs = null,
  retrievedAt,
  providerRevisedAt = null,
  expiresAt = null,
  intervalS = 0,
  measurementWindows = null,
  values,
  quality = 'ok',
  synthetic = false,
  dataset = null,
  edition = '2026-12-15.1',
  attribution = 'Town of Provincetown via Davis WeatherLink',
}) {
  const obsIso = observedAt ?? davisEpochToUtc(davisTs);
  let windowStartAt = null;
  let windowEndAt = null;
  if (kind === 'archive') {
    [windowStartAt, windowEndAt] = davisIntervalToWindow(obsIso, intervalS);
  }
  validateFieldValues(values);
  const units = {};
  for (const field of Object.keys(values)) {
    units[field] = FIELD_DICTIONARY.fields[field].canonical_unit;
  }
  const record = {
    version: 1,
    dataset:
      dataset ??
      (kind === 'archive' ? 'weather.history-harbor' : 'weather.observed-harbor'),
    edition,
    station,
    sensor,
    source: 'weatherlink',
    kind,
    observed_at: obsIso,
    window_start_at: windowStartAt,
    window_end_at: windowEndAt,
    interval_s: intervalS,
    retrieved_at: retrievedAt,
    provider_revised_at: providerRevisedAt,
    expires_at: expiresAt,
    values,
    units,
    vertical_reference: null,
    quality,
    permitted_fields: Object.keys(values).filter(f => PUBLIC_FIELDS.includes(f)),
    attribution,
    mapping_version: `weatherlink-${FIELD_DICTIONARY.dictionary_edition}`,
    withdrawn: false,
    synthetic,
  };
  validateObservation(record, { allowSynthetic: true, expectedUnits: units });
  if (measurementWindows) {
    return { ...record, _measurement_windows_s: measurementWindows };
  }
  return record;
}

export function assertNoSyntheticInLiveResponse(rows) {
  for (const row of rows) {
    assertLiveSafe(row);
  }
}
