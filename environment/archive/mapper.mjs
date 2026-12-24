/**
 * Maps Davis WeatherLink /v2/historic sensor payloads to #131/#138 archive records.
 * - Preserves interval-end semantics: window = (observed_at - interval_s, observed_at]
 * - Reads actual archive interval duration (e.g., 300s 5-min or 900s 15-min)
 * - Enforces public field allowlist and rejects synthetic inputs in live mode
 */

import { assertLiveSafe, davisEpochToUtc } from '../../observations/contract.mjs';
import {
  buildWeatherlinkObservation,
  inhgToHpa,
  mphToKnots,
  normalizeWindDeg,
  projectByAccessTier,
  rainClicksToInches,
} from '../contract/contract.mjs';

function numOrNull(v) {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function resolveIntervalSeconds(raw, sensorObj, fallbackIntervalS = null) {
  const candidates = [raw.arch_int, raw.interval_s, sensorObj?.arch_int, fallbackIntervalS];
  for (const cand of candidates) {
    if (Number.isInteger(cand) && cand > 0) return cand;
  }
  throw new Error('Archive record missing positive integer arch_int / interval_s');
}

export function mapHistoricPayload(
  payload,
  {
    station = 'harbor-weather',
    retrievedAt,
    mode = 'live',
    synthetic = false,
    edition = '2026-12-15.1',
    defaultIntervalS = null,
    providerRevisedAt = null,
  } = {}
) {
  if (!payload || typeof payload !== 'object' || !Array.isArray(payload.sensors)) {
    throw new Error('Malformed Davis historic payload: missing sensors array');
  }
  if (!retrievedAt) {
    throw new Error('mapHistoricPayload requires retrievedAt UTC ISO timestamp');
  }
  if (mode === 'live' && (payload.synthetic === true || synthetic === true)) {
    assertLiveSafe({ synthetic: true });
  }

  const rows = [];
  for (const sensorObj of payload.sensors) {
    const records = Array.isArray(sensorObj?.data) ? sensorObj.data : [];
    for (const raw of records) {
      if (!raw || typeof raw !== 'object' || !Number.isInteger(raw.ts)) continue;

      const intervalS = resolveIntervalSeconds(raw, sensorObj, defaultIntervalS);
      const obsAt = davisEpochToUtc(raw.ts);
      const revAt =
        raw.modified_at && Number.isInteger(raw.modified_at)
          ? davisEpochToUtc(raw.modified_at)
          : raw.provider_revised_at || providerRevisedAt || obsAt;

      const hasOutdoor =
        'wind_speed_avg' in raw ||
        'wind_speed_last' in raw ||
        'temp_avg' in raw ||
        'temp_out' in raw ||
        'temp' in raw ||
        'rainfall_in' in raw ||
        'rainfall_clicks' in raw ||
        'hum_last' in raw ||
        'hum_out' in raw ||
        'hum' in raw;
      const hasBarometer = 'bar_sea_level' in raw || 'bar_absolute' in raw;

      if (hasOutdoor) {
        const rainSize = raw.rain_size ?? sensorObj?.rain_size ?? 1;
        const rainIn =
          raw.rainfall_in !== undefined
            ? numOrNull(raw.rainfall_in)
            : raw.rainfall_clicks !== undefined
              ? rainClicksToInches(numOrNull(raw.rainfall_clicks), rainSize)
              : null;
        const rainRateInHr =
          raw.rain_rate_hi_in !== undefined
            ? numOrNull(raw.rain_rate_hi_in)
            : raw.rain_rate_last_in !== undefined
              ? numOrNull(raw.rain_rate_last_in)
              : raw.rain_rate_hi !== undefined
                ? rainClicksToInches(numOrNull(raw.rain_rate_hi), rainSize)
                : null;

        const windSpeedRaw = raw.wind_speed_avg ?? raw.wind_speed_last;
        const windGustRaw = raw.wind_speed_hi ?? raw.wind_speed_hi_last_10_min;
        const windDirRaw = raw.wind_dir_of_prevail ?? raw.wind_dir_scalar_avg_last_10_min ?? raw.wind_dir_last;
        const windGustDirRaw = raw.wind_speed_hi_dir ?? raw.wind_dir_at_hi_speed ?? raw.wind_dir_at_hi_speed_last_10_min;

        const outdoorValues = {
          wind_speed_kt: mphToKnots(numOrNull(windSpeedRaw)),
          wind_gust_kt: mphToKnots(numOrNull(windGustRaw)),
          wind_from_deg_true: normalizeWindDeg(numOrNull(windDirRaw)),
          wind_gust_from_deg_true: normalizeWindDeg(numOrNull(windGustDirRaw)),
          temp_f: numOrNull(raw.temp_avg ?? raw.temp_out ?? raw.temp),
          temp_hi_f: numOrNull(raw.temp_hi),
          temp_lo_f: numOrNull(raw.temp_lo),
          rh_pct: numOrNull(raw.hum_last ?? raw.hum_out ?? raw.hum),
          dew_point_f: numOrNull(raw.dew_point_last ?? raw.dew_point_out ?? raw.dew_point),
          rain_rate_in_hr: rainRateInHr,
          rain_in: rainIn,
          solar_wm2: numOrNull(raw.solar_rad_avg ?? raw.solar_rad),
          uv_index: numOrNull(raw.uv_index_avg ?? raw.uv_index),
        };
        const nonNullCount = Object.values(outdoorValues).filter(v => v !== null).length;
        const row = buildWeatherlinkObservation({
          station,
          sensor: 'outdoor',
          kind: 'archive',
          observedAt: obsAt,
          retrievedAt,
          providerRevisedAt: revAt,
          expiresAt: null,
          intervalS,
          values: outdoorValues,
          quality:
            raw.quality ||
            (nonNullCount === Object.keys(outdoorValues).length
              ? 'ok'
              : nonNullCount > 0
                ? 'partial'
                : 'missing'),
          synthetic: Boolean(payload.synthetic || synthetic),
          dataset: 'weather.history-harbor',
          edition,
        });
        rows.push(projectByAccessTier(row, 'public'));
      }

      if (hasBarometer) {
        const barSea = numOrNull(raw.bar_sea_level);
        const barValues = {
          bar_sea_level_inhg: barSea,
          bar_sea_level_hpa: inhgToHpa(barSea),
          bar_absolute_inhg: numOrNull(raw.bar_absolute),
        };
        const validBar = Object.values(barValues).filter(v => v !== null).length;
        const row = buildWeatherlinkObservation({
          station,
          sensor: 'barometer',
          kind: 'archive',
          observedAt: obsAt,
          retrievedAt,
          providerRevisedAt: revAt,
          expiresAt: null,
          intervalS,
          values: barValues,
          quality:
            raw.quality ||
            (validBar === Object.keys(barValues).length
              ? 'ok'
              : validBar > 0
                ? 'partial'
                : 'missing'),
          synthetic: Boolean(payload.synthetic || synthetic),
          dataset: 'weather.history-harbor',
          edition,
        });
        rows.push(projectByAccessTier(row, 'public'));
      }
    }
  }

  return rows;
}
