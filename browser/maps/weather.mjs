/**
 * Shared operational spatial weather, wave, MSLP isobar, and station overlay client (#206-#209).
 * Zero-build ESM shared by data-catalog and harbormaster-forecast.
 */

export const SPATIAL_WEATHER_ASSET_IDS = Object.freeze([
  'weather.wind-10m',
  'weather.waves',
  'weather.mslp',
]);

export const SPATIAL_WEATHER_VIEWS = Object.freeze([
  'harbor',
  'cape-cod-bay',
  'new-england',
  'northeast',
  'north-atlantic',
]);

export const DISPLAY_TIMEZONE = 'America/New_York';
export const HPA_TO_INHG = 0.029529983071445;
export const KT_TO_MS = 0.514444;
export const M_TO_FT = 3.280839895;
export const HRRR_DOMAIN_BBOX = Object.freeze([-134.1, 21.14, -60.92, 52.62]);

export const HARBOR_SHELTER_DISCLAIMER =
  'Regional 0.16-0.25 deg wave grids cannot resolve Provincetown Harbor breakwater shelter, Long Point shoaling, or individual waterfront property exposure.';
export const WAVE_WATER_LEVEL_DISCLAIMER =
  'Never add significant wave height (Hs) directly to tide or storm surge water levels.';
export const STATION_EXTRAPOLATION_DISCLAIMER =
  'Station observations are point measurements only and are never extrapolated into regional fields.';

export const ECMWF_MIRROR_POLICY = Object.freeze({
  primary: 'https://storage.googleapis.com/ecmwf-open-data/',
  fallback: 'https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/',
  blockedDirectUrl: 'https://data.ecmwf.int/forecasts/',
  note: 'Direct data.ecmwf.int returns HTTP 401; use GCP Open Data mirror (200/206, CORS *) primary with AWS S3 fallback.',
});

export const STATION_CAVEATS = Object.freeze({
  provincetown_obs: 'observations.provincetown-ma.gov is currently NXDOMAIN/no-CORS; degrade cleanly without substitution.',
  ndbc_44018: 'NDBC 44018 returns HTTP 404 and lacks browser CORS.',
  ndbc_44029: 'NDBC 44029 reports water temperature (WTMP) only and lacks browser CORS.',
  pvhm3_sentinel: 'NOAA PVHM3 sentinel values <= -900 (e.g. -999, -9999) are masked to null.',
});

export function sanitizeSignedZero(val, decimals = 1) {
  if (typeof val !== 'number' || !Number.isFinite(val)) return null;
  const factor = 10 ** decimals;
  const rounded = Math.round(val * factor) / factor;
  return Object.is(rounded, -0) || rounded === 0 ? 0 : rounded;
}

export function fromToTowardDeg(fromDeg) {
  if (typeof fromDeg !== 'number' || !Number.isFinite(fromDeg)) return null;
  return sanitizeSignedZero(((fromDeg + 180) % 360 + 360) % 360, 1);
}

export function towardToFromDeg(towardDeg) {
  if (typeof towardDeg !== 'number' || !Number.isFinite(towardDeg)) return null;
  return sanitizeSignedZero(((towardDeg + 180) % 360 + 360) % 360, 1);
}

export function circularLerpDeg(d0, d1, alpha) {
  if (!Number.isFinite(d0) || !Number.isFinite(d1)) return null;
  const r0 = (d0 * Math.PI) / 180;
  const r1 = (d1 * Math.PI) / 180;
  const u = (1 - alpha) * Math.sin(r0) + alpha * Math.sin(r1);
  const v = (1 - alpha) * Math.cos(r0) + alpha * Math.cos(r1);
  if (Math.hypot(u, v) < 1e-9) {
    return sanitizeSignedZero(((d0 % 360) + 360) % 360, 1);
  }
  const deg = ((Math.atan2(u, v) * 180) / Math.PI + 360) % 360;
  return sanitizeSignedZero(deg, 1);
}

export function rotateHrrrWindLccToEarth(
  uLcc,
  vLcc,
  lonDeg,
  rotcon = Math.sin((38.5 * Math.PI) / 180),
  lonXx = -97.5,
) {
  if (![uLcc, vLcc, lonDeg].every(Number.isFinite)) return [null, null];
  const angle = rotcon * (((lonDeg - lonXx) * Math.PI) / 180);
  const s = Math.sin(angle);
  const c = Math.cos(angle);
  return [c * uLcc + s * vLcc, -s * uLcc + c * vLcc];
}

export function isOutsideModelCoverage(modelId, lon, lat) {
  if (!Number.isFinite(lon) || !Number.isFinite(lat)) return true;
  if (modelId === 'hrrr') {
    const [w, s, e, n] = HRRR_DOMAIN_BBOX;
    return lon < w || lon > e || lat < s || lat > n;
  }
  return lon < -180 || lon > 180 || lat < -90 || lat > 90;
}

function bracketAxis(axis, val) {
  if (!Array.isArray(axis) || axis.length < 2) return null;
  const asc = axis[axis.length - 1] > axis[0];
  const lo = asc ? axis[0] : axis[axis.length - 1];
  const hi = asc ? axis[axis.length - 1] : axis[0];
  if (val < lo - 1e-9 || val > hi + 1e-9) return null;
  const clamped = Math.min(Math.max(val, lo), hi);
  for (let i = 0; i < axis.length - 1; i += 1) {
    const a = axis[i];
    const b = axis[i + 1];
    if ((asc && a <= clamped && clamped <= b) || (!asc && a >= clamped && clamped >= b)) {
      const span = b - a;
      const t = Math.abs(span) < 1e-12 ? 0 : (clamped - a) / span;
      return [i, i + 1, t];
    }
  }
  return null;
}

export function sampleGridBilinear(
  longitudes,
  latitudes,
  flatGrid,
  lon,
  lat,
  { isCircularDeg = false, modelId = null } = {},
) {
  if (modelId && isOutsideModelCoverage(modelId, lon, lat)) return null;
  const ix = bracketAxis(longitudes, lon);
  const iy = bracketAxis(latitudes, lat);
  if (!ix || !iy || !Array.isArray(flatGrid)) return null;
  const [c0, c1, tx] = ix;
  const [r0, r1, ty] = iy;
  const ncols = longitudes.length;
  const v00 = flatGrid[r0 * ncols + c0];
  const v10 = flatGrid[r0 * ncols + c1];
  const v01 = flatGrid[r1 * ncols + c0];
  const v11 = flatGrid[r1 * ncols + c1];
  if ([v00, v10, v01, v11].some((v) => v == null || typeof v !== 'number' || !Number.isFinite(v))) {
    return null;
  }
  if (isCircularDeg) {
    const top = circularLerpDeg(v00, v10, tx);
    const bot = circularLerpDeg(v01, v11, tx);
    return circularLerpDeg(top, bot, ty);
  }
  const top = (1 - tx) * v00 + tx * v10;
  const bot = (1 - tx) * v01 + tx * v11;
  return sanitizeSignedZero((1 - ty) * top + ty * bot, 3);
}

export function formatEasternCursor(utcIso) {
  const ms = typeof utcIso === 'number' ? utcIso : Date.parse(utcIso);
  if (!Number.isFinite(ms)) return null;
  const d = new Date(ms);
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: DISPLAY_TIMEZONE,
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    weekday: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hour12: true,
    timeZoneName: 'short',
  });
  const parts = Object.fromEntries(fmt.formatToParts(d).map((p) => [p.type, p.value]));
  const offFmt = new Intl.DateTimeFormat('en-US', {
    timeZone: DISPLAY_TIMEZONE,
    timeZoneName: 'longOffset',
  });
  const off = offFmt.formatToParts(d).find((p) => p.type === 'timeZoneName')?.value || 'GMT-05:00';
  return {
    utc: d.toISOString().replace(/\.\d{3}Z$/, 'Z'),
    eastern_label: `${parts.weekday} ${parts.month} ${parts.day}, ${parts.hour}:${parts.minute} ${parts.dayPeriod} ${parts.timeZoneName || 'ET'}`,
    tz_abbr: parts.timeZoneName || 'ET',
    utc_offset: off.replace('GMT', '') || '-05:00',
  };
}

export function buildComparisonHorizon(anchorUtcIso, windowHours) {
  if (![12, 24, 48].includes(windowHours)) {
    throw new Error(`Unsupported comparison horizon ${windowHours}; expected 12, 24, or 48`);
  }
  const startMs = Date.parse(anchorUtcIso);
  if (!Number.isFinite(startMs)) throw new Error(`Invalid anchorUtcIso: ${anchorUtcIso}`);
  const stepMs = 900 * 1000;
  const steps = windowHours * 4;
  const ticks = [];
  for (let i = 0; i <= steps; i += 1) {
    ticks.push(formatEasternCursor(startMs + i * stepMs));
  }
  return { window_hours: windowHours, step_minutes: 15, ticks };
}

export function evaluateModelTimeBracket(validTimes, cursorUtcIso, nativeStepSeconds = null) {
  if (!Array.isArray(validTimes) || validTimes.length === 0) {
    return { available: false, reason: 'empty_series' };
  }
  const targetMs = Date.parse(cursorUtcIso);
  const timesMs = validTimes.map((t) => Date.parse(t));
  if (!Number.isFinite(targetMs) || timesMs.some((t) => !Number.isFinite(t))) {
    return { available: false, reason: 'invalid_timestamp' };
  }
  if (targetMs < timesMs[0] || targetMs > timesMs[timesMs.length - 1]) {
    return { available: false, reason: 'outside_horizon' };
  }
  for (let i = 0; i < timesMs.length; i += 1) {
    if (timesMs[i] === targetMs) {
      return {
        available: true,
        i0: i,
        i1: i,
        alpha: 0,
        interpolated: false,
        method: 'native_step',
        native_step_seconds: nativeStepSeconds,
        bracket_times: [validTimes[i]],
      };
    }
    if (i + 1 < timesMs.length && timesMs[i] < targetMs && targetMs < timesMs[i + 1]) {
      const alpha = (targetMs - timesMs[i]) / (timesMs[i + 1] - timesMs[i]);
      return {
        available: true,
        i0: i,
        i1: i + 1,
        alpha,
        interpolated: true,
        method: 'linear_temporal_interpolation',
        native_step_seconds: nativeStepSeconds,
        bracket_times: [validTimes[i], validTimes[i + 1]],
      };
    }
  }
  return { available: false, reason: 'outside_horizon' };
}

function sampleFieldAtCursor(viewDoc, fieldName, bracket, lon, lat, modelId, isCircularDeg = false) {
  const series = viewDoc?.data?.[fieldName];
  if (!Array.isArray(series)) return null;
  const g0 = series[bracket.i0];
  const lons = viewDoc.grid.longitudes;
  const lats = viewDoc.grid.latitudes;
  const v0 = sampleGridBilinear(lons, lats, g0, lon, lat, { isCircularDeg, modelId });
  if (!bracket.interpolated) return v0;
  const v1 = sampleGridBilinear(lons, lats, series[bracket.i1], lon, lat, { isCircularDeg, modelId });
  if (v0 == null || v1 == null) return null;
  if (isCircularDeg) return circularLerpDeg(v0, v1, bracket.alpha);
  return sanitizeSignedZero((1 - bracket.alpha) * v0 + bracket.alpha * v1, 2);
}

function checkOperationalAndExpiry(pack, modelDoc, nowMs) {
  if (!pack || pack.synthetic === true || pack.data_kind === 'simulation') {
    return { ok: false, expired: true, status: 'rejected_synthetic', reason: 'simulation_rejected_as_operational' };
  }
  const expMs = Date.parse(modelDoc?.expires_at || '');
  const expired = !Number.isFinite(expMs) || nowMs > expMs;
  return {
    ok: true,
    expired,
    status: expired ? 'expired' : 'active',
    expires_at: modelDoc?.expires_at || null,
  };
}

export function getWindLegendSpec(modelMeta = {}) {
  return {
    sustained: {
      label: '10 m Sustained Wind',
      units: 'kt',
      stops: [
        { kt: 0, label: 'Calm (<0.1 kt)' },
        { kt: 10, label: '10 kt' },
        { kt: 20, label: '20 kt' },
        { kt: 34, label: '34 kt (Gale)' },
        { kt: 48, label: '48 kt (Storm)' },
      ],
    },
    gust: {
      label: 'Surface Wind Gusts',
      units: 'kt',
      separateFromSustained: true,
      note: 'Reported independently; null when omitted by provider.',
    },
    model: modelMeta.model || null,
    run_id: modelMeta.run_id || null,
  };
}

export function evaluateWindAtPoint(
  pack,
  { view = 'harbor', model = 'hrrr', lon, lat, cursorUtcIso, nowMs = Date.now(), allowExpired = false } = {},
) {
  const mdoc = pack?.models?.[model];
  const vdoc = mdoc?.views?.[view];
  if (!mdoc || !vdoc) return { available: false, reason: 'missing_model_or_view' };
  const gate = checkOperationalAndExpiry(pack, mdoc, nowMs);
  if (!gate.ok) return { available: false, ...gate };
  if (gate.expired && !allowExpired) {
    return { available: false, expired: true, status: 'expired', expires_at: gate.expires_at, model_id: model, run_id: mdoc.run_id };
  }
  if (isOutsideModelCoverage(model, lon, lat)) {
    return { available: false, outside_coverage: true, status: 'outside_coverage', model_id: model, run_id: mdoc.run_id };
  }
  const bracket = evaluateModelTimeBracket(mdoc.valid_times, cursorUtcIso, mdoc.native_step_seconds);
  if (!bracket.available) return { available: false, reason: bracket.reason, model_id: model, run_id: mdoc.run_id };

  const u10 = sampleFieldAtCursor(vdoc, 'u10_ms', bracket, lon, lat, model, false);
  const v10 = sampleFieldAtCursor(vdoc, 'v10_ms', bracket, lon, lat, model, false);
  const spdKt = sampleFieldAtCursor(vdoc, 'wind_speed_kt', bracket, lon, lat, model, false);
  const gustKt = sampleFieldAtCursor(vdoc, 'wind_gust_kt', bracket, lon, lat, model, false);
  const fromDeg = sampleFieldAtCursor(vdoc, 'wind_from_deg', bracket, lon, lat, model, true);

  if (u10 == null || v10 == null || spdKt == null) {
    return { available: false, reason: 'missing_cell', model_id: model, run_id: mdoc.run_id };
  }
  const calmThreshold = mdoc.conventions?.calm_threshold_ms ?? 0.05;
  const speedMs = Math.hypot(u10, v10);
  const calm = speedMs <= calmThreshold;
  const towardDeg = fromDeg == null ? null : fromToTowardDeg(fromDeg);

  return {
    available: true,
    status: gate.status,
    expired: gate.expired,
    data_kind: 'forecast',
    synthetic: false,
    model_id: model,
    model: mdoc.model,
    provider: mdoc.provider,
    run_id: mdoc.run_id,
    run_time: mdoc.run_time,
    issued_at: mdoc.issued_at,
    expires_at: mdoc.expires_at,
    interpolated: bracket.interpolated,
    method: bracket.method,
    bracket_times: bracket.bracket_times,
    native_step_seconds: mdoc.native_step_seconds,
    u10_ms: sanitizeSignedZero(u10, 3),
    v10_ms: sanitizeSignedZero(v10, 3),
    wind_speed_kt: sanitizeSignedZero(spdKt, 2),
    wind_gust_kt: gustKt == null ? null : sanitizeSignedZero(gustKt, 2),
    missing_gust: gustKt == null,
    wind_from_deg: fromDeg,
    wind_toward_deg: towardDeg,
    calm,
    outside_coverage: false,
    units: { sustained: 'kt', gust: 'kt', vector: 'm/s', direction: 'deg_true' },
    legend: getWindLegendSpec(mdoc),
    station_disclaimer: STATION_EXTRAPOLATION_DISCLAIMER,
  };
}

export function buildStaticWindBarbs(samplePoints, sampleFn) {
  const barbs = [];
  for (const pt of samplePoints) {
    const res = sampleFn(pt.lon, pt.lat);
    if (!res || !res.available) continue;
    barbs.push({
      lon: pt.lon,
      lat: pt.lat,
      wind_speed_kt: res.wind_speed_kt,
      wind_gust_kt: res.wind_gust_kt,
      wind_from_deg: res.wind_from_deg,
      wind_toward_deg: res.wind_toward_deg,
      calm: Boolean(res.calm),
    });
  }
  return barbs;
}

export function stepWindParticles(particles, sampleUvFn, opts = {}) {
  const reducedMotion = Boolean(opts.reducedMotion);
  if (reducedMotion) {
    const points = particles.map((p) => ({ lon: p.lon, lat: p.lat }));
    return {
      mode: 'static_barbs',
      animating: false,
      barbs: buildStaticWindBarbs(points, sampleUvFn),
      particles: particles.map((p) => ({ ...p, vx: 0, vy: 0 })),
    };
  }
  const dtSec = Number.isFinite(opts.dtSeconds) ? opts.dtSeconds : 60;
  const degPerMeter = 1 / 111320;
  const next = particles.map((p) => {
    const sample = sampleUvFn(p.lon, p.lat);
    if (!sample || !sample.available || !Number.isFinite(sample.u10_ms) || !Number.isFinite(sample.v10_ms)) {
      return { ...p, active: false };
    }
    const cosLat = Math.max(0.2, Math.cos((p.lat * Math.PI) / 180));
    const dLon = (sample.u10_ms * dtSec * degPerMeter) / cosLat;
    const dLat = sample.v10_ms * dtSec * degPerMeter;
    return {
      ...p,
      lon: p.lon + dLon,
      lat: p.lat + dLat,
      u10_ms: sample.u10_ms,
      v10_ms: sample.v10_ms,
      active: true,
    };
  });
  return { mode: 'animated_particles', animating: true, particles: next, barbs: [] };
}

export function getWaveLegendSpec(modelMeta = {}, component = 'total_sea') {
  return {
    component,
    label: component === 'swell' ? 'Primary Swell Height' : component === 'wind_waves' ? 'Wind-Wave Height' : 'Significant Wave Height (Total Sea)',
    units: 'ft',
    period_measure: component === 'swell' ? 'swell_period (s)' : 'mean_wave_period (s)',
    direction_convention: 'meteorological_from_deg_true (arrows show travel toward)',
    source_resolution: modelMeta.views?.harbor?.grid?.resolution || '0.16-0.25 deg',
    harbor_shelter_disclaimer: HARBOR_SHELTER_DISCLAIMER,
    water_level_rule: WAVE_WATER_LEVEL_DISCLAIMER,
  };
}

export function evaluateWavesAtPoint(
  pack,
  { view = 'harbor', model = 'ecmwf-wam', component = 'total_sea', lon, lat, cursorUtcIso, nowMs = Date.now(), allowExpired = false } = {},
) {
  const mdoc = pack?.models?.[model];
  const vdoc = mdoc?.views?.[view];
  if (!mdoc || !vdoc) return { available: false, reason: 'missing_model_or_view' };
  const gate = checkOperationalAndExpiry(pack, mdoc, nowMs);
  if (!gate.ok) return { available: false, ...gate };
  if (gate.expired && !allowExpired) {
    return { available: false, expired: true, status: 'expired', expires_at: gate.expires_at, model_id: model, run_id: mdoc.run_id };
  }
  if (isOutsideModelCoverage(model, lon, lat)) {
    return {
      available: false,
      outside_coverage: true,
      masked: true,
      status: 'outside_coverage',
      harbor_shelter_disclaimer: HARBOR_SHELTER_DISCLAIMER,
      add_hs_to_water_level: false,
    };
  }
  const bracket = evaluateModelTimeBracket(mdoc.valid_times, cursorUtcIso, mdoc.native_step_seconds);
  if (!bracket.available) return { available: false, reason: bracket.reason, model_id: model, run_id: mdoc.run_id };

  const hField = component === 'swell' ? 'swell_height_ft' : component === 'wind_waves' ? 'wind_wave_height_ft' : 'wave_height_ft';
  const pField = component === 'swell' ? 'swell_period_s' : component === 'wind_waves' ? 'wind_wave_period_s' : 'wave_period_s';
  const dField = component === 'swell' ? 'swell_from_deg' : component === 'wind_waves' ? 'wind_wave_from_deg' : 'wave_from_deg';

  const heightFt = sampleFieldAtCursor(vdoc, hField, bracket, lon, lat, model, false);
  const periodS = sampleFieldAtCursor(vdoc, pField, bracket, lon, lat, model, false);
  const fromDeg = sampleFieldAtCursor(vdoc, dField, bracket, lon, lat, model, true);

  if (heightFt == null) {
    return {
      available: false,
      masked: true,
      reason: component === 'total_sea' ? 'land_or_missing_cell' : 'partition_unavailable_or_masked',
      component,
      model_id: model,
      run_id: mdoc.run_id,
      source_resolution: vdoc.grid?.resolution || null,
      harbor_shelter_disclaimer: HARBOR_SHELTER_DISCLAIMER,
      water_level_rule: WAVE_WATER_LEVEL_DISCLAIMER,
      add_hs_to_water_level: false,
    };
  }
  const heightM = sanitizeSignedZero(heightFt / M_TO_FT, 3);
  return {
    available: true,
    masked: false,
    status: gate.status,
    expired: gate.expired,
    data_kind: 'forecast',
    synthetic: false,
    component,
    model_id: model,
    model: mdoc.model,
    provider: mdoc.provider,
    run_id: mdoc.run_id,
    expires_at: mdoc.expires_at,
    interpolated: bracket.interpolated,
    method: bracket.method,
    wave_height_ft: sanitizeSignedZero(heightFt, 2),
    wave_height_m: heightM,
    wave_period_s: periodS == null ? null : sanitizeSignedZero(periodS, 1),
    period_measure: component === 'swell' ? 'swell_period' : 'mean_wave_period',
    wave_from_deg: fromDeg,
    wave_toward_deg: fromDeg == null ? null : fromToTowardDeg(fromDeg),
    direction_convention: 'meteorological_from_deg_true',
    travel_convention: '(wave_from_deg + 180) % 360',
    source_resolution: vdoc.grid?.resolution || null,
    harbor_shelter_disclaimer: HARBOR_SHELTER_DISCLAIMER,
    water_level_rule: WAVE_WATER_LEVEL_DISCLAIMER,
    add_hs_to_water_level: false,
    legend: getWaveLegendSpec(mdoc, component),
  };
}

export function computeMslpTendency3h(seriesHpa, validTimes, idx, runId, prevRunId = null) {
  if (prevRunId != null && prevRunId !== runId) {
    return { available: false, delta_3h_hpa: null, delta_3h_inhg: null, formatted_label: 'Unavailable', reason: 'incompatible_run' };
  }
  if (!Array.isArray(seriesHpa) || !Array.isArray(validTimes) || idx <= 0 || idx >= seriesHpa.length) {
    return { available: false, delta_3h_hpa: null, delta_3h_inhg: null, formatted_label: 'Unavailable', reason: 'missing_history' };
  }
  const tCur = Date.parse(validTimes[idx]);
  let prevIdx = -1;
  for (let j = idx - 1; j >= 0; j -= 1) {
    if (Math.abs(tCur - Date.parse(validTimes[j]) - 10800 * 1000) <= 60 * 1000) {
      prevIdx = j;
      break;
    }
  }
  if (prevIdx < 0) {
    return { available: false, delta_3h_hpa: null, delta_3h_inhg: null, formatted_label: 'Unavailable', reason: 'missing_history' };
  }
  const cur = seriesHpa[idx];
  const prev = seriesHpa[prevIdx];
  if (cur == null || prev == null || !Number.isFinite(cur) || !Number.isFinite(prev)) {
    return { available: false, delta_3h_hpa: null, delta_3h_inhg: null, formatted_label: 'Unavailable', reason: 'missing_value' };
  }
  const dHpa = sanitizeSignedZero(cur - prev, 1);
  const dInhg = sanitizeSignedZero((cur - prev) * HPA_TO_INHG, 2);
  const signHpa = dHpa > 0 ? '+' : '';
  const signInhg = dInhg > 0 ? '+' : '';
  return {
    available: true,
    delta_3h_hpa: dHpa,
    delta_3h_inhg: dInhg,
    formatted_label: `${signHpa}${dHpa.toFixed(1)} mb (${signInhg}${dInhg.toFixed(2)} inHg)`,
    reason: null,
  };
}

export function extractMslpIsobars(longitudes, latitudes, flatGrid, { intervalHpa = 4, minHpa = 940, maxHpa = 1056 } = {}) {
  if (!Array.isArray(longitudes) || !Array.isArray(latitudes) || !Array.isArray(flatGrid)) return [];
  const ncols = longitudes.length;
  const nrows = latitudes.length;
  if (ncols < 2 || nrows < 2) return [];

  const CASE_EDGES = [
    [], [[3, 2]], [[2, 1]], [[3, 1]], [[0, 1]], [[3, 0], [2, 1]], [[0, 2]], [[3, 0]],
    [[3, 0]], [[0, 2]], [[0, 1], [3, 2]], [[0, 1]], [[3, 1]], [[2, 1]], [[3, 2]], [],
  ];
  const interp = (a, b, lv) => (Math.abs(b - a) < 1e-9 ? 0.5 : Math.max(0, Math.min(1, (lv - a) / (b - a))));
  const edgePt = (e, c, r, tl, tr, br, bl, lv) => {
    let u = c;
    let v = r;
    if (e === 0) u = c + interp(tl, tr, lv);
    else if (e === 1) { u = c + 1; v = r + interp(tr, br, lv); }
    else if (e === 2) { u = c + interp(bl, br, lv); v = r + 1; }
    else if (e === 3) { v = r + interp(tl, bl, lv); }
    const uc = Math.floor(u);
    const ut = u - uc;
    const lon = uc + 1 < ncols ? longitudes[uc] + ut * (longitudes[uc + 1] - longitudes[uc]) : longitudes[ncols - 1];
    const vr = Math.floor(v);
    const vt = v - vr;
    const lat = vr + 1 < nrows ? latitudes[vr] + vt * (latitudes[vr + 1] - latitudes[vr]) : latitudes[nrows - 1];
    return [Number(lon.toFixed(5)), Number(lat.toFixed(5))];
  };

  const results = [];
  for (let lv = minHpa; lv <= maxHpa; lv += intervalHpa) {
    const segs = [];
    for (let r = 0; r < nrows - 1; r += 1) {
      for (let c = 0; c < ncols - 1; c += 1) {
        const tl = flatGrid[r * ncols + c];
        const tr = flatGrid[r * ncols + c + 1];
        const bl = flatGrid[(r + 1) * ncols + c];
        const br = flatGrid[(r + 1) * ncols + c + 1];
        if ([tl, tr, br, bl].some((x) => x == null || typeof x !== 'number' || !Number.isFinite(x))) continue;
        const mask = (tl >= lv ? 8 : 0) | (tr >= lv ? 4 : 0) | (br >= lv ? 2 : 0) | (bl >= lv ? 1 : 0);
        for (const [e0, e1] of CASE_EDGES[mask]) {
          segs.push([edgePt(e0, c, r, tl, tr, br, bl, lv), edgePt(e1, c, r, tl, tr, br, bl, lv)]);
        }
      }
    }
    if (segs.length > 0) results.push({ level: lv, segments: segs });
  }
  return results;
}

function cleanSentinel(val, floor = -900) {
  if (val == null || typeof val === 'boolean') return null;
  const n = Number(val);
  return Number.isFinite(n) && n > floor ? n : null;
}

export function normalizeStationObservations({
  usgs = null,
  pvhm3 = null,
  kpvcMetar = null,
  ndbc44018 = null,
  ndbc44029 = null,
  customObservations = null,
} = {}) {
  const usgsVal = cleanSentinel(usgs?.water_level_ft ?? usgs?.value);
  const pvhm3Val = cleanSentinel(pvhm3?.primary ?? pvhm3?.stage_ft_mllw);
  const kpvcWind = cleanSentinel(kpvcMetar?.wind_speed_kt, -1);
  const kpvcGust = cleanSentinel(kpvcMetar?.wind_gust_kt, -1);
  const kpvcDir = cleanSentinel(kpvcMetar?.wind_from_deg, -1);
  const kpvcMslp = cleanSentinel(kpvcMetar?.mslp_hpa, 800);
  const wtmp44029 = cleanSentinel(ndbc44029?.wtmp_c ?? ndbc44029?.water_temp_c, -50);

  const outages = [];
  if (!usgs || usgsVal == null) outages.push('usgs_macmillan');
  if (!pvhm3 || pvhm3Val == null) outages.push('pvhm3');
  if (!kpvcMetar || (kpvcWind == null && kpvcMslp == null)) outages.push('kpvc');
  if (!ndbc44018 || ndbc44018.status === 'offline') outages.push('ndbc_44018');
  if (!customObservations || customObservations.status === 'nxdomain' || customObservations.available === false) {
    outages.push('observations.provincetown-ma.gov');
  }

  return {
    data_kind: 'observation',
    synthetic: false,
    separated_from_forecasts: true,
    inverse_barometer_applied: false,
    silent_substitution: false,
    degraded: outages.length > 0,
    outages,
    stations: {
      usgs_macmillan: {
        station_id: 'usgs-macmillan',
        available: usgsVal != null,
        datum: 'NAVD88',
        epoch: '1988',
        units: 'ft',
        value: usgsVal,
        valid_time: usgs?.valid_time || usgs?.observed_at || null,
      },
      pvhm3: {
        station_id: 'PVHM3',
        available: pvhm3Val != null,
        datum: 'MLLW',
        epoch: '1983-2001',
        units: 'ft',
        value: pvhm3Val,
        valid_time: pvhm3?.validTime || pvhm3?.valid_time || null,
      },
      kpvc: {
        station_id: 'KPVC',
        available: kpvcWind != null || kpvcMslp != null,
        wind_speed_kt: kpvcWind,
        wind_gust_kt: kpvcGust,
        gust_reported: kpvcGust != null,
        wind_from_deg: kpvcDir,
        mslp_hpa: kpvcMslp,
        valid_time: kpvcMetar?.valid_time || kpvcMetar?.observed_at || null,
      },
      ndbc_44018: {
        station_id: '44018',
        available: false,
        reason: STATION_CAVEATS.ndbc_44018,
      },
      ndbc_44029: {
        station_id: '44029',
        available: wtmp44029 != null,
        partial: true,
        wtmp_c: wtmp44029,
        reason: STATION_CAVEATS.ndbc_44029,
      },
    },
  };
}

export function evaluateWeatherCursorState(
  packsByLayer,
  {
    view = 'harbor',
    modelByLayer = { wind: 'hrrr', waves: 'ecmwf-wam', pressure: 'ecmwf-ifs' },
    lon = -70.1822,
    lat = 42.0497,
    cursorUtcIso,
    nowMs = Date.now(),
    allowExpired = false,
    stations = {},
    reducedMotion = false,
    isobarIntervalHpa = 4,
  } = {},
) {
  const cursor = formatEasternCursor(cursorUtcIso);
  const wind = evaluateWindAtPoint(packsByLayer['weather.wind-10m'], {
    view,
    model: modelByLayer.wind || 'hrrr',
    lon,
    lat,
    cursorUtcIso,
    nowMs,
    allowExpired,
  });
  const waves = evaluateWavesAtPoint(packsByLayer['weather.waves'], {
    view,
    model: modelByLayer.waves || 'ecmwf-wam',
    lon,
    lat,
    cursorUtcIso,
    nowMs,
    allowExpired,
  });
  const pPack = packsByLayer['weather.mslp'];
  const pModelId = modelByLayer.pressure || 'ecmwf-ifs';
  const pMdoc = pPack?.models?.[pModelId];
  const pVdoc = pMdoc?.views?.[view];
  let pressure = { available: false, reason: 'missing_model_or_view' };
  let isobars = [];
  if (pMdoc && pVdoc) {
    const gate = checkOperationalAndExpiry(pPack, pMdoc, nowMs);
    if (!gate.ok) {
      pressure = { available: false, ...gate };
    } else if (gate.expired && !allowExpired) {
      pressure = { available: false, expired: true, status: 'expired', expires_at: gate.expires_at };
    } else {
      const bracket = evaluateModelTimeBracket(pMdoc.valid_times, cursorUtcIso, pMdoc.native_step_seconds);
      if (bracket.available) {
        const mslpHpa = sampleFieldAtCursor(pVdoc, 'mslp_hpa', bracket, lon, lat, pModelId, false);
        const seriesPt = pMdoc.valid_times.map((_, i) =>
          sampleGridBilinear(pVdoc.grid.longitudes, pVdoc.grid.latitudes, pVdoc.data.mslp_hpa[i], lon, lat, {
            modelId: pModelId,
          }),
        );
        const tendency = computeMslpTendency3h(seriesPt, pMdoc.valid_times, bracket.i0, pMdoc.run_id);
        isobars = extractMslpIsobars(
          pVdoc.grid.longitudes,
          pVdoc.grid.latitudes,
          pVdoc.data.mslp_hpa[bracket.i0],
          { intervalHpa: isobarIntervalHpa },
        );
        pressure = {
          available: mslpHpa != null,
          status: gate.status,
          expired: gate.expired,
          model_id: pModelId,
          run_id: pMdoc.run_id,
          expires_at: pMdoc.expires_at,
          interpolated: bracket.interpolated,
          mslp_hpa: mslpHpa == null ? null : sanitizeSignedZero(mslpHpa, 1),
          mslp_inhg: mslpHpa == null ? null : sanitizeSignedZero(mslpHpa * HPA_TO_INHG, 2),
          tendency_3h: tendency,
          inverse_barometer_applied: false,
        };
      }
    }
  }
  const stationState = normalizeStationObservations(stations);
  return {
    cursor,
    view,
    reducedMotion: Boolean(reducedMotion),
    windRenderMode: reducedMotion ? 'static_barbs' : 'animated_particles',
    wind,
    waves,
    pressure,
    isobars,
    stations: stationState,
    silent_model_substitution: false,
    add_hs_to_water_level: false,
    inverse_barometer_applied: false,
  };
}
