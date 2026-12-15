/**
 * Maps Davis WeatherLink /v2/current payloads to #131/#138 observation records.
 * Keeps missing fields null, enforces public field allowlists, and rejects synthetic rows in live mode.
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

const DEFAULT_MAX_AGE_SECONDS = 900; // 15 minutes (3x 5-minute poll interval)

function numOrNull(v) {
  if (v === null || v === undefined) return null;
  const n = Number(v);
  if (!Number.isFinite(n)) return null;
  return n;
}

function addSecondsIso(utcIso, seconds) {
  const ms = Date.parse(utcIso) + seconds * 1000;
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function mapCurrentPayload(
  payload,
  {
    station = 'harbor-weather',
    retrievedAt,
    maxAgeSeconds = DEFAULT_MAX_AGE_SECONDS,
    mode = 'live',
    synthetic = false,
    edition = '2026-12-15.1',
  } = {}
) {
  if (!payload || typeof payload !== 'object' || !Array.isArray(payload.sensors)) {
    throw new Error('Malformed Davis current payload: missing sensors array');
  }
  if (mode === 'live' && (payload.synthetic === true || synthetic === true)) {
    assertLiveSafe({ synthetic: true });
  }

  const rows = [];
  for (const sensorObj of payload.sensors) {
    const records = Array.isArray(sensorObj?.data) ? sensorObj.data : [];
    if (!records.length) continue;
    const raw = records[0];
    if (!raw || typeof raw !== 'object' || !Number.isInteger(raw.ts)) continue;
    const obsAt = davisEpochToUtc(raw.ts);
    const expiresAt = addSecondsIso(obsAt, maxAgeSeconds);

    // Detect barometer vs outdoor ISS fields
    const hasOutdoor =
      'wind_speed_last' in raw ||
      'temp' in raw ||
      'hum' in raw ||
      'rain_rate_last_in' in raw ||
      'rain_rate_last' in raw;
    const hasBarometer = 'bar_sea_level' in raw || 'bar_absolute' in raw;

    if (hasOutdoor) {
      const rainSize = raw.rain_size ?? 1;
      const rainRateInHr =
        raw.rain_rate_last_in !== undefined
          ? numOrNull(raw.rain_rate_last_in)
          : raw.rain_rate_last !== undefined
            ? rainClicksToInches(numOrNull(raw.rain_rate_last), rainSize)
            : null;
      const outdoorValues = {
        wind_speed_kt: mphToKnots(numOrNull(raw.wind_speed_last)),
        wind_speed_avg_2m_kt: mphToKnots(numOrNull(raw.wind_speed_avg_last_2_min)),
        wind_speed_avg_10m_kt: mphToKnots(numOrNull(raw.wind_speed_avg_last_10_min)),
        wind_gust_kt: mphToKnots(numOrNull(raw.wind_speed_hi_last_10_min)),
        wind_gust_2m_kt: mphToKnots(numOrNull(raw.wind_speed_hi_last_2_min)),
        wind_from_deg_true: normalizeWindDeg(numOrNull(raw.wind_dir_last)),
        wind_gust_from_deg_true: normalizeWindDeg(numOrNull(raw.wind_dir_at_hi_speed_last_10_min)),
        temp_f: numOrNull(raw.temp),
        rh_pct: numOrNull(raw.hum),
        dew_point_f: numOrNull(raw.dew_point),
        rain_rate_in_hr: rainRateInHr,
        rain_day_cumulative_in: numOrNull(raw.rainfall_daily_in),
        solar_wm2: numOrNull(raw.solar_rad),
        uv_index: numOrNull(raw.uv_index),
      };
      const nonUndefinedCount = Object.values(outdoorValues).filter(v => v !== null).length;
      const row = buildWeatherlinkObservation({
        station,
        sensor: 'outdoor',
        kind: 'current',
        observedAt: obsAt,
        retrievedAt,
        providerRevisedAt: obsAt,
        expiresAt,
        intervalS: 0,
        measurementWindows: {
          wind_speed_kt: 0,
          wind_speed_avg_2m_kt: 120,
          wind_speed_avg_10m_kt: 600,
          wind_gust_kt: 600,
          wind_gust_2m_kt: 120,
        },
        values: outdoorValues,
        quality: nonUndefinedCount === Object.keys(outdoorValues).length ? 'ok' : nonUndefinedCount > 0 ? 'partial' : 'missing',
        synthetic: Boolean(payload.synthetic || synthetic),
        dataset: 'weather.observed-harbor',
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
        bar_trend_inhg_3h: numOrNull(raw.bar_trend),
      };
      const validBar = Object.values(barValues).filter(v => v !== null).length;
      const row = buildWeatherlinkObservation({
        station,
        sensor: 'barometer',
        kind: 'current',
        observedAt: obsAt,
        retrievedAt,
        providerRevisedAt: obsAt,
        expiresAt,
        intervalS: 0,
        values: barValues,
        quality: validBar === Object.keys(barValues).length ? 'ok' : validBar > 0 ? 'partial' : 'missing',
        synthetic: Boolean(payload.synthetic || synthetic),
        dataset: 'weather.observed-harbor',
        edition,
      });
      rows.push(projectByAccessTier(row, 'public'));
    }
  }

  return rows;
}
