/**
 * Switchable WeatherLink local collector (disabled by default; #136).
 * Maps permitted local readings to kind='local' contract envelopes without device IDs or LAN IPs.
 */

import {
  PUBLIC_FIELDS,
  inhgToHpa,
  mphToKnots,
  normalizeWindDeg,
  rainClicksToInches,
  validateFieldValues,
} from '../contract/contract.mjs';
import { filterPermittedFields, formatUtcIso, validateObservation } from '../../observations/contract.mjs';
import { evaluateLocalCompatibility } from './compatibility.mjs';

const WEATHER_DATASET_LOCAL = 'weather.observed-harbor';
const WEATHER_EDITION = '2026-12-15.1';
const ATTRIBUTION = 'Town of Provincetown via Davis WeatherLink';

export function mapLocalPayloadToObservations(payload, { retrievedAt, synthetic = false, mode = 'http_10s' } = {}) {
  const retIso = retrievedAt || formatUtcIso(Date.now());
  const conditions = Array.isArray(payload?.data?.conditions)
    ? payload.data.conditions
    : Array.isArray(payload?.conditions)
      ? payload.conditions
      : [];
  const rawTs = payload?.data?.ts ?? payload?.ts;
  if (!Number.isInteger(rawTs) || rawTs <= 0) {
    throw new Error('Missing integer Unix timestamp ts in local WeatherLink Live payload');
  }

  const obsMs = rawTs * 1000;
  const windowSec = mode === 'udp_2_5s' ? 3 : 10;
  const obsIso = formatUtcIso(obsMs);
  const winStartIso = formatUtcIso(obsMs - windowSec * 1000);
  const expiresIso = formatUtcIso(obsMs + 30 * 1000);
  const rainSizeCode = payload?.rain_size ?? 1;

  const outdoorValues = {};
  const barometerValues = {};

  for (const cond of conditions) {
    // Strip device identifiers (lsid, did, tx_id, rx_state, battery_status, local IP) completely
    if ('wind_speed_last' in cond || 'temp' in cond || 'hum' in cond || 'rain_rate_last' in cond) {
      if (cond.wind_speed_last != null) outdoorValues.wind_speed_kt = mphToKnots(cond.wind_speed_last);
      if (cond.wind_dir_last != null) outdoorValues.wind_from_deg_true = normalizeWindDeg(cond.wind_dir_last);
      if (cond.wind_speed_hi_last_2_min != null) outdoorValues.wind_gust_kt = mphToKnots(cond.wind_speed_hi_last_2_min);
      if (cond.wind_dir_at_hi_speed_last_2_min != null) {
        outdoorValues.wind_gust_from_deg_true = normalizeWindDeg(cond.wind_dir_at_hi_speed_last_2_min);
      }
      if (cond.temp != null) outdoorValues.temp_f = Number(cond.temp);
      if (cond.hum != null) outdoorValues.rh_pct = Number(cond.hum);
      if (cond.dew_point != null) outdoorValues.dew_point_f = Number(cond.dew_point);
      if (cond.rainfall_last_15_min != null) {
        outdoorValues.rain_in = rainClicksToInches(cond.rainfall_last_15_min, rainSizeCode);
      } else if (cond.rain_rate_hi_in_last_15_min != null) {
        outdoorValues.rain_rate_in_hr = rainClicksToInches(cond.rain_rate_hi_in_last_15_min, rainSizeCode);
      }
    }
    if ('bar_sea_level' in cond || 'bar_abs' in cond) {
      if (cond.bar_sea_level != null) {
        const hg = Number(cond.bar_sea_level);
        barometerValues.bar_sea_level_inhg = hg;
        barometerValues.bar_sea_level_hpa = inhgToHpa(hg);
      }
      if (cond.bar_abs != null) barometerValues.bar_absolute_inhg = Number(cond.bar_abs);
    }
  }

  const outRows = [];
  if (Object.keys(outdoorValues).length > 0) {
    validateFieldValues(outdoorValues);
    const units = {
      ...(outdoorValues.wind_speed_kt !== undefined ? { wind_speed_kt: 'kn' } : {}),
      ...(outdoorValues.wind_from_deg_true !== undefined ? { wind_from_deg_true: 'deg_true' } : {}),
      ...(outdoorValues.wind_gust_kt !== undefined ? { wind_gust_kt: 'kn' } : {}),
      ...(outdoorValues.wind_gust_from_deg_true !== undefined ? { wind_gust_from_deg_true: 'deg_true' } : {}),
      ...(outdoorValues.temp_f !== undefined ? { temp_f: 'degF' } : {}),
      ...(outdoorValues.rh_pct !== undefined ? { rh_pct: 'percent' } : {}),
      ...(outdoorValues.dew_point_f !== undefined ? { dew_point_f: 'degF' } : {}),
      ...(outdoorValues.rain_in !== undefined ? { rain_in: 'in' } : {}),
      ...(outdoorValues.rain_rate_in_hr !== undefined ? { rain_rate_in_hr: 'in/hr' } : {}),
    };
    const row = filterPermittedFields(
      {
        version: 1,
        dataset: WEATHER_DATASET_LOCAL,
        edition: WEATHER_EDITION,
        station: 'harbor-weather',
        sensor: 'outdoor',
        source: 'weatherlink',
        kind: 'local',
        observed_at: obsIso,
        window_start_at: winStartIso,
        window_end_at: obsIso,
        interval_s: windowSec,
        retrieved_at: retIso,
        provider_revised_at: obsIso,
        expires_at: expiresIso,
        values: outdoorValues,
        units,
        quality: 'ok',
        permitted_fields: PUBLIC_FIELDS,
        attribution: ATTRIBUTION,
        mapping_version: 'wl-local-v1',
        withdrawn: false,
        synthetic,
      },
      PUBLIC_FIELDS
    );
    validateObservation(row, { allowSynthetic: synthetic });
    outRows.push(row);
  }

  if (Object.keys(barometerValues).length > 0) {
    validateFieldValues(barometerValues);
    const units = {
      ...(barometerValues.bar_sea_level_inhg !== undefined ? { bar_sea_level_inhg: 'inHg' } : {}),
      ...(barometerValues.bar_sea_level_hpa !== undefined ? { bar_sea_level_hpa: 'hPa' } : {}),
      ...(barometerValues.bar_absolute_inhg !== undefined ? { bar_absolute_inhg: 'inHg' } : {}),
    };
    const row = filterPermittedFields(
      {
        version: 1,
        dataset: WEATHER_DATASET_LOCAL,
        edition: WEATHER_EDITION,
        station: 'harbor-weather',
        sensor: 'barometer',
        source: 'weatherlink',
        kind: 'local',
        observed_at: obsIso,
        window_start_at: winStartIso,
        window_end_at: obsIso,
        interval_s: windowSec,
        retrieved_at: retIso,
        provider_revised_at: obsIso,
        expires_at: expiresIso,
        values: barometerValues,
        units,
        quality: 'ok',
        permitted_fields: PUBLIC_FIELDS,
        attribution: ATTRIBUTION,
        mapping_version: 'wl-local-v1',
        withdrawn: false,
        synthetic,
      },
      PUBLIC_FIELDS
    );
    validateObservation(row, { allowSynthetic: synthetic });
    outRows.push(row);
  }
  return outRows;
}

export class WeatherLinkLocalCollector {
  constructor({ enabled = false, maxBuffer = 120, compatibilityProbe = null, uploader = null } = {}) {
    this.enabled = Boolean(enabled);
    this.maxBuffer = maxBuffer;
    this.compatibility = evaluateLocalCompatibility(compatibilityProbe || {});
    this.uploader = uploader;
    this.buffer = [];
    this.droppedCount = 0;
  }

  setEnabled(flag) {
    this.enabled = Boolean(flag);
  }

  ingestSample(payload, opts = {}) {
    if (!this.enabled) {
      return { status: 'disabled', reason: 'Local WeatherLink pilot is disabled by default (#136)', rows: [] };
    }
    if (!this.compatibility.compatible) {
      return {
        status: 'pilot-not-run',
        reason: this.compatibility.blockers.join(' '),
        rows: [],
      };
    }
    const rows = mapLocalPayloadToObservations(payload, opts);
    for (const r of rows) {
      if (this.buffer.length >= this.maxBuffer) {
        this.buffer.shift();
        this.droppedCount += 1;
      }
      this.buffer.push(r);
    }
    return { status: 'buffered', rows, buffered_count: this.buffer.length, dropped_count: this.droppedCount };
  }

  async flushOutbound({ authToken = null } = {}) {
    if (!this.enabled || !this.buffer.length) {
      return { sent: 0, remaining: this.buffer.length, skipped: !this.enabled };
    }
    if (!authToken || typeof authToken !== 'string' || !authToken.trim()) {
      throw new Error('Authenticated outbound token required when local pilot forwarding is enabled');
    }
    if (typeof this.uploader !== 'function') {
      throw new Error('No uploader transport configured');
    }
    const batch = this.buffer.splice(0, this.buffer.length);
    await this.uploader({ authorization: `Bearer ${authToken}`, rows: batch });
    return { sent: batch.length, remaining: 0, skipped: false };
  }
}
