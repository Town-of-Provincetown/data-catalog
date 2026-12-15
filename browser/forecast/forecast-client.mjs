/**
 * Reference browser/Node ES module client for Town of Provincetown V3 operational forecasts.
 * Reads published wind, wave, and MSLP manifests/subsets alongside live NOAA PVHM3 & CO-OPS 8446121.
 */

export const REGIONS = Object.freeze({
  harbor: {
    id: 'harbor',
    label: 'Harbor',
    bbox_wgs84: [-70.26, 42.01, -70.13, 42.09],
    description: 'Provincetown Harbor, Long Point, and MacMillan Pier waterfront',
  },
  'cape-cod-bay': {
    id: 'cape-cod-bay',
    label: 'Cape Cod Bay',
    bbox_wgs84: [-70.75, 41.68, -69.95, 42.15],
    description: 'Cape Cod Bay fetch and approaches to Provincetown Harbor',
  },
  'new-england': {
    id: 'new-england',
    label: 'New England',
    bbox_wgs84: [-71.5, 40.75, -66.5, 44.5],
    description: 'Southern New England, Cape Cod, and Gulf of Maine coastal waters',
  },
  northeast: {
    id: 'northeast',
    label: 'Northeast',
    bbox_wgs84: [-77.0, 36.0, -64.0, 45.5],
    description: 'US Northeast and Mid-Atlantic continental shelf storm track',
  },
  'north-atlantic': {
    id: 'north-atlantic',
    label: 'North Atlantic',
    bbox_wgs84: [-82.0, 20.0, -10.0, 62.0],
    description: 'Basin-scale North Atlantic synoptic storm and swell generation area',
  },
});

export const DISPLAY_TIMEZONE = 'America/New_York';
export const PVHM3_STAGEFLOW_URL = 'https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow';
export const COOPS_DATAGETTER_URL = 'https://api.tidesandcurrents.noaa.gov/api/prod/datagetter';
export const WATER_DATUM = 'MLLW';
export const WATER_DATUM_EPOCH = '1983-2001';
export const HPA_TO_INHG = 0.029529983071445;

export function parseUtcMs(iso) {
  if (typeof iso !== 'string' || !iso.endsWith('Z')) return NaN;
  return Date.parse(iso);
}

export function formatUtcIso(ms) {
  if (!Number.isFinite(ms)) return null;
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function formatEasternTime(utcIso) {
  const ms = typeof utcIso === 'number' ? utcIso : parseUtcMs(utcIso);
  if (!Number.isFinite(ms)) return null;
  const date = new Date(ms);
  const partsFmt = new Intl.DateTimeFormat('en-US', {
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
  const parts = Object.fromEntries(partsFmt.formatToParts(date).map(p => [p.type, p.value]));
  const tzAbbr = parts.timeZoneName || 'ET';
  const offsetFmt = new Intl.DateTimeFormat('en-US', {
    timeZone: DISPLAY_TIMEZONE,
    timeZoneName: 'longOffset',
  });
  const offPart = offsetFmt.formatToParts(date).find(p => p.type === 'timeZoneName')?.value || 'GMT-05:00';
  const utcOffset = offPart.replace('GMT', '') || '-05:00';
  return {
    utc: formatUtcIso(ms),
    eastern_label: `${parts.weekday} ${parts.month} ${parts.day}, ${parts.hour}:${parts.minute} ${parts.dayPeriod} ${tzAbbr}`,
    tz_abbr: tzAbbr,
    utc_offset: utcOffset,
  };
}

export function buildUtcWindowTicks(anchorUtcIso, windowHours) {
  if (![12, 24, 48].includes(windowHours)) {
    throw new Error(`Unsupported windowHours=${windowHours}; expected 12, 24, or 48`);
  }
  const startMs = parseUtcMs(anchorUtcIso);
  if (!Number.isFinite(startMs)) {
    throw new Error(`Invalid anchorUtcIso: ${anchorUtcIso}`);
  }
  const count = windowHours * 4;
  const ticks = [];
  for (let i = 0; i <= count; i += 1) {
    const ms = startMs + i * 15 * 60 * 1000;
    ticks.push(formatEasternTime(ms));
  }
  return {
    window_hours: windowHours,
    step_minutes: 15,
    start_utc: formatUtcIso(startMs),
    end_utc: formatUtcIso(startMs + windowHours * 3600 * 1000),
    ticks,
  };
}

export function checkExpiry(payload, nowMs = Date.now()) {
  if (!payload || typeof payload !== 'object') {
    return { expired: true, expires_at: null, reason: 'missing_payload' };
  }
  if (!payload.expires_at) {
    return { expired: true, expires_at: null, reason: 'missing_expires_at' };
  }
  const expMs = parseUtcMs(payload.expires_at);
  if (!Number.isFinite(expMs)) {
    return { expired: true, expires_at: payload.expires_at, reason: 'invalid_expires_at' };
  }
  if (nowMs > expMs) {
    return {
      expired: true,
      expires_at: payload.expires_at,
      reason: `expired_at_${payload.expires_at}`,
    };
  }
  return { expired: false, expires_at: payload.expires_at, reason: null };
}

export function validateOperationalPayload(payload) {
  if (!payload || typeof payload !== 'object') {
    return { ok: false, reason: 'missing_payload' };
  }
  if (payload.synthetic === true || payload.data_kind === 'simulation') {
    return { ok: false, reason: 'simulation_rejected_as_operational' };
  }
  return { ok: true, reason: null };
}

function circularLerpDeg(d0, d1, alpha) {
  const r0 = (d0 * Math.PI) / 180;
  const r1 = (d1 * Math.PI) / 180;
  const u = (1 - alpha) * Math.sin(r0) + alpha * Math.sin(r1);
  const v = (1 - alpha) * Math.cos(r0) + alpha * Math.cos(r1);
  if (Math.hypot(u, v) < 1e-9) return Math.round(((d0 % 360) + 360) % 360 * 10) / 10;
  const deg = ((Math.atan2(u, v) * 180) / Math.PI + 360) % 360;
  return Math.round(deg * 10) / 10;
}

export function evaluateCursorSeries(nativeTimes, values, cursorUtcIso, kind = 'scalar', nativeStepSeconds = null) {
  if (!Array.isArray(nativeTimes) || !Array.isArray(values) || nativeTimes.length === 0 || nativeTimes.length !== values.length) {
    return {
      available: false,
      reason: 'empty_series',
      cursor_utc: cursorUtcIso,
      interpolated: false,
      method: 'none',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes || [],
      bracket_times: [],
      value: null,
    };
  }
  const targetMs = parseUtcMs(cursorUtcIso);
  const parsed = nativeTimes.map(parseUtcMs);
  if (!Number.isFinite(targetMs) || parsed.some(t => !Number.isFinite(t))) {
    return {
      available: false,
      reason: 'invalid_timestamp',
      cursor_utc: cursorUtcIso,
      interpolated: false,
      method: 'none',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: [],
      value: null,
    };
  }
  if (targetMs < parsed[0] || targetMs > parsed[parsed.length - 1]) {
    return {
      available: false,
      reason: 'outside_horizon',
      cursor_utc: cursorUtcIso,
      interpolated: false,
      method: 'none',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: [],
      value: null,
    };
  }

  for (let i = 0; i < parsed.length; i += 1) {
    if (parsed[i] === targetMs) {
      const val = values[i];
      if (val === null || val === undefined) {
        return {
          available: false,
          reason: 'missing_native_value',
          cursor_utc: cursorUtcIso,
          interpolated: false,
          method: 'native_exact',
          native_step_seconds: nativeStepSeconds,
          native_timestamps: nativeTimes,
          bracket_times: [nativeTimes[i]],
          value: null,
        };
      }
      return {
        available: true,
        reason: null,
        cursor_utc: cursorUtcIso,
        interpolated: false,
        method: 'native_exact',
        native_step_seconds: nativeStepSeconds,
        native_timestamps: nativeTimes,
        bracket_times: [nativeTimes[i]],
        value: val,
      };
    }
  }

  let hi = parsed.findIndex(t => t > targetMs);
  let lo = hi - 1;
  const v0 = values[lo];
  const v1 = values[hi];
  const bracket = [nativeTimes[lo], nativeTimes[hi]];
  if (v0 === null || v0 === undefined || v1 === null || v1 === undefined) {
    return {
      available: false,
      reason: 'missing_bracket_value',
      cursor_utc: cursorUtcIso,
      interpolated: false,
      method: 'none',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: bracket,
      value: null,
    };
  }
  const alpha = (targetMs - parsed[lo]) / (parsed[hi] - parsed[lo]);

  if (kind === 'scalar') {
    return {
      available: true,
      reason: null,
      cursor_utc: cursorUtcIso,
      interpolated: true,
      method: 'linear_15m_from_native',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: bracket,
      value: Math.round(((1 - alpha) * v0 + alpha * v1) * 1000) / 1000,
    };
  }

  if (kind === 'wind_vector') {
    if (v0.u10_ms == null || v1.u10_ms == null || v0.v10_ms == null || v1.v10_ms == null) {
      return {
        available: false,
        reason: 'missing_bracket_value',
        cursor_utc: cursorUtcIso,
        interpolated: false,
        method: 'none',
        native_step_seconds: nativeStepSeconds,
        native_timestamps: nativeTimes,
        bracket_times: bracket,
        value: null,
      };
    }
    const u = (1 - alpha) * v0.u10_ms + alpha * v1.u10_ms;
    const v = (1 - alpha) * v0.v10_ms + alpha * v1.v10_ms;
    const speedMs = Math.hypot(u, v);
    const speedKt = Math.round(speedMs * (3600 / 1852) * 100) / 100;
    const calm = speedMs < 0.05;
    let fromDeg = null;
    let towardDeg = null;
    if (!calm) {
      fromDeg = Math.round((((Math.atan2(-u, -v) * 180) / Math.PI) + 360) % 360 * 10) / 10;
      towardDeg = Math.round(((fromDeg + 180) % 360) * 10) / 10;
    }
    const gustKt = v0.wind_gust_kt != null && v1.wind_gust_kt != null
      ? Math.round(((1 - alpha) * v0.wind_gust_kt + alpha * v1.wind_gust_kt) * 100) / 100
      : null;
    return {
      available: true,
      reason: null,
      cursor_utc: cursorUtcIso,
      interpolated: true,
      method: 'vector_linear_15m_from_native',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: bracket,
      value: {
        u10_ms: Math.round(u * 1000) / 1000,
        v10_ms: Math.round(v * 1000) / 1000,
        wind_speed_kt: speedKt,
        wind_gust_kt: gustKt,
        wind_from_deg: fromDeg,
        wind_toward_deg: towardDeg,
        calm,
      },
    };
  }

  if (kind === 'wave_vector') {
    if (v0.wave_height_ft == null || v1.wave_height_ft == null) {
      return {
        available: false,
        reason: 'missing_bracket_value',
        cursor_utc: cursorUtcIso,
        interpolated: false,
        method: 'none',
        native_step_seconds: nativeStepSeconds,
        native_timestamps: nativeTimes,
        bracket_times: bracket,
        value: null,
      };
    }
    const lerpPartition = (p0, p1) => {
      if (!p0 || !p1) return null;
      const h0 = p0.height_ft ?? p0.wave_height_ft;
      const h1 = p1.height_ft ?? p1.wave_height_ft;
      if (h0 == null || h1 == null) return null;
      const pr0 = p0.period_s ?? p0.wave_period_s;
      const pr1 = p1.period_s ?? p1.wave_period_s;
      const d0 = p0.from_deg ?? p0.wave_from_deg;
      const d1 = p1.from_deg ?? p1.wave_from_deg;
      const ph = Math.round(((1 - alpha) * h0 + alpha * h1) * 100) / 100;
      const pp = pr0 != null && pr1 != null
        ? Math.round(((1 - alpha) * pr0 + alpha * pr1) * 100) / 100
        : null;
      const pd = d0 != null && d1 != null
        ? circularLerpDeg(d0, d1, alpha)
        : null;
      return {
        height_ft: ph,
        period_s: pp,
        from_deg: pd,
        toward_deg: pd != null ? Math.round(((pd + 180) % 360) * 10) / 10 : null,
      };
    };
    const h = Math.round(((1 - alpha) * v0.wave_height_ft + alpha * v1.wave_height_ft) * 100) / 100;
    const p = v0.wave_period_s != null && v1.wave_period_s != null
      ? Math.round(((1 - alpha) * v0.wave_period_s + alpha * v1.wave_period_s) * 100) / 100
      : null;
    const dFrom = v0.wave_from_deg != null && v1.wave_from_deg != null
      ? circularLerpDeg(v0.wave_from_deg, v1.wave_from_deg, alpha)
      : null;
    return {
      available: true,
      reason: null,
      cursor_utc: cursorUtcIso,
      interpolated: true,
      method: 'vector_linear_15m_from_native',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: bracket,
      value: {
        wave_height_ft: h,
        wave_period_s: p,
        wave_from_deg: dFrom,
        wave_toward_deg: dFrom != null ? Math.round(((dFrom + 180) % 360) * 10) / 10 : null,
        wind_waves: lerpPartition(v0.wind_waves, v1.wind_waves),
        swell: lerpPartition(v0.swell, v1.swell),
      },
    };
  }

  if (kind === 'pressure') {
    if (v0.mslp_hpa == null || v1.mslp_hpa == null) {
      return {
        available: false,
        reason: 'missing_bracket_value',
        cursor_utc: cursorUtcIso,
        interpolated: false,
        method: 'none',
        native_step_seconds: nativeStepSeconds,
        native_timestamps: nativeTimes,
        bracket_times: bracket,
        value: null,
      };
    }
    const hpa = Math.round(((1 - alpha) * v0.mslp_hpa + alpha * v1.mslp_hpa) * 100) / 100;
    const inhg = Math.round(hpa * HPA_TO_INHG * 1000) / 1000;
    const val = { mslp_hpa: hpa, mslp_inhg: inhg };
    if (v0.delta_3h_hpa != null && v1.delta_3h_hpa != null) {
      const dhpa = Math.round(((1 - alpha) * v0.delta_3h_hpa + alpha * v1.delta_3h_hpa) * 100) / 100;
      const dinhg = Math.round(dhpa * HPA_TO_INHG * 1000) / 1000;
      val.delta_3h_hpa = dhpa;
      val.delta_3h_inhg = dinhg;
      val.trend = dhpa > 0.5 ? 'rising' : (dhpa < -0.5 ? 'falling' : 'steady');
      val.change_reason = null;
    } else {
      val.delta_3h_hpa = null;
      val.delta_3h_inhg = null;
      val.trend = 'unavailable';
      val.change_reason = v1.change_reason || v0.change_reason || 'missing_history';
    }
    return {
      available: true,
      reason: null,
      cursor_utc: cursorUtcIso,
      interpolated: true,
      method: 'linear_15m_from_native',
      native_step_seconds: nativeStepSeconds,
      native_timestamps: nativeTimes,
      bracket_times: bracket,
      value: val,
    };
  }

  throw new Error(`Unsupported cursor kind: ${kind}`);
}

export function parsePvhm3Stageflow(json, nowMs = Date.now(), maxObsAgeSec = 1200, maxFcAgeSec = 21600) {
  const validPt = d => d && typeof d.primary === 'number' && Number.isFinite(d.primary) && d.primary > -900;
  const obsPoints = (Array.isArray(json?.observed?.data) ? json.observed.data : [])
    .filter(validPt)
    .map(d => ({ valid_time: formatUtcIso(Date.parse(d.validTime)), stage_ft_mllw: d.primary }))
    .filter(d => d.valid_time);
  const fcPoints = (Array.isArray(json?.forecast?.data) ? json.forecast.data : [])
    .filter(validPt)
    .map(d => ({ valid_time: formatUtcIso(Date.parse(d.validTime)), stage_ft_mllw: d.primary }))
    .filter(d => d.valid_time);

  const latestObs = obsPoints.length ? obsPoints[obsPoints.length - 1] : null;
  const obsAgeSec = latestObs ? Math.round((nowMs - parseUtcMs(latestObs.valid_time)) / 1000) : null;
  const obsStatus = !latestObs ? 'missing' : obsAgeSec > maxObsAgeSec ? 'stale' : 'fresh';

  const fcIssued = json?.forecast?.issuedTime ? formatUtcIso(Date.parse(json.forecast.issuedTime)) : null;
  const fcAgeSec = fcIssued ? Math.round((nowMs - parseUtcMs(fcIssued)) / 1000) : null;
  const fcStatus = !fcPoints.length ? 'missing' : (fcAgeSec != null && fcAgeSec > maxFcAgeSec) ? 'stale' : 'fresh';

  return {
    station_id: 'PVHM3',
    data_kind_observed: 'observation',
    data_kind_forecast: 'forecast',
    synthetic: false,
    datum: WATER_DATUM,
    datum_epoch: WATER_DATUM_EPOCH,
    units: 'ft',
    observed: {
      status: obsStatus,
      latest: latestObs,
      age_seconds: obsAgeSec,
      max_age_seconds: maxObsAgeSec,
      points: obsPoints,
    },
    forecast: {
      status: fcStatus,
      issued_at: fcIssued,
      age_seconds: fcAgeSec,
      max_age_seconds: maxFcAgeSec,
      points: fcPoints,
    },
  };
}

export function parseCoopsPredictions(json) {
  const list = Array.isArray(json?.predictions) ? json.predictions : [];
  const points = list
    .map(p => {
      const iso = typeof p?.t === 'string' ? p.t.trim().replace(' ', 'T') + ':00Z' : null;
      const val = Number(p?.v);
      return iso && Number.isFinite(parseUtcMs(iso)) && Number.isFinite(val)
        ? { valid_time: iso, tide_ft_mllw: val }
        : null;
    })
    .filter(Boolean);
  return {
    station_id: '8446121',
    data_kind: 'astronomical',
    synthetic: false,
    datum: WATER_DATUM,
    datum_epoch: WATER_DATUM_EPOCH,
    units: 'ft',
    points,
  };
}

export function buildCoopsUrl(nowMs = Date.now(), hoursAhead = 72) {
  const pad = n => String(n).padStart(2, '0');
  const ymd = ms => {
    const d = new Date(ms);
    return `${d.getUTCFullYear()}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}`;
  };
  const params = new URLSearchParams({
    product: 'predictions',
    application: 'ptown-harbor-tools',
    station: '8446121',
    datum: WATER_DATUM,
    units: 'english',
    time_zone: 'gmt',
    format: 'json',
    begin_date: ymd(nowMs - 12 * 3600 * 1000),
    end_date: ymd(nowMs + hoursAhead * 3600 * 1000),
  });
  return `${COOPS_DATAGETTER_URL}?${params.toString()}`;
}

export function evaluateLayerAtCursor({ subset, manifest, stationKey, cursorUtcIso, nowMs = Date.now() }) {
  if (!subset || !manifest) {
    return { status: 'missing', available: false, reason: 'no_published_subset', synthetic: false };
  }
  const opCheck = validateOperationalPayload(subset);
  if (!opCheck.ok) {
    return { status: 'rejected', available: false, reason: opCheck.reason, synthetic: true };
  }
  const exp = checkExpiry(subset, nowMs);
  if (exp.expired) {
    return {
      status: 'expired',
      available: false,
      reason: exp.reason,
      expires_at: exp.expires_at,
      run_time: subset.run_time,
      issued_at: subset.issued_at,
      model: subset.model,
      data_kind: subset.data_kind,
      synthetic: false,
    };
  }
  const station = subset.stations?.[stationKey];
  if (!station) {
    return {
      status: 'unavailable',
      available: false,
      reason: 'station_missing_in_region',
      model: subset.model,
      data_kind: subset.data_kind,
      synthetic: false,
    };
  }
  if (!station.in_coverage || station.status !== 'available') {
    return {
      status: station.status,
      available: false,
      reason: station.reason || station.status,
      model: subset.model,
      data_kind: subset.data_kind,
      synthetic: false,
      coverage: subset.coverage,
    };
  }
  const kind = subset.layer === 'wind' ? 'wind_vector' : subset.layer === 'waves' ? 'wave_vector' : 'pressure';
  const cur = evaluateCursorSeries(subset.valid_times, station.series, cursorUtcIso, kind, subset.native_step_seconds);
  return {
    status: cur.available ? 'fresh' : 'unavailable',
    available: cur.available,
    reason: cur.reason,
    dataset: subset.dataset,
    model: subset.model,
    run_id: subset.run_id,
    run_time: subset.run_time,
    issued_at: subset.issued_at,
    expires_at: subset.expires_at,
    native_step_seconds: subset.native_step_seconds,
    data_kind: subset.data_kind,
    synthetic: false,
    units: subset.units,
    conventions: subset.conventions,
    coverage: subset.coverage,
    cursor: cur,
  };
}

export function alignWaterAtCursor(pvhm3Parsed, coopsParsed, cursorUtcIso) {
  let astro = { available: false, reason: 'missing_coops', value: null };
  if (coopsParsed?.points?.length) {
    astro = evaluateCursorSeries(
      coopsParsed.points.map(p => p.valid_time),
      coopsParsed.points.map(p => p.tide_ft_mllw),
      cursorUtcIso,
      'scalar',
      360
    );
  }
  let forecast = { available: false, reason: 'missing_pvhm3_forecast', value: null };
  if (pvhm3Parsed?.forecast?.points?.length) {
    forecast = evaluateCursorSeries(
      pvhm3Parsed.forecast.points.map(p => p.valid_time),
      pvhm3Parsed.forecast.points.map(p => p.stage_ft_mllw),
      cursorUtcIso,
      'scalar',
      3600
    );
  }
  const surgeFt = forecast.available && astro.available
    ? Math.round((forecast.value - astro.value) * 1000) / 1000
    : null;

  return {
    datum: WATER_DATUM,
    datum_epoch: WATER_DATUM_EPOCH,
    units: 'ft',
    cursor_utc: cursorUtcIso,
    observed_status: pvhm3Parsed?.observed?.status || 'offline',
    observed_latest: pvhm3Parsed?.observed?.latest || null,
    forecast_status: pvhm3Parsed?.forecast?.status || 'offline',
    forecast_issued_at: pvhm3Parsed?.forecast?.issued_at || null,
    forecast_stage_ft_mllw: forecast.available ? forecast.value : null,
    forecast_interpolated: forecast.interpolated || false,
    astro_tide_ft_mllw: astro.available ? astro.value : null,
    surge_ft: surgeFt,
    note: 'Original NOAA PVHM3 tide/surge and CO-OPS 8446121 preserved in MLLW (1983-2001); wave heights and barometric adjustments are never added.',
  };
}

export async function fetchJsonSafe(fetchFn, url) {
  try {
    const res = await fetchFn(url, { cache: 'no-store' });
    if (!res || !res.ok) {
      return { ok: false, status: res?.status || 0, data: null, error: `HTTP ${res?.status || 0}` };
    }
    const data = await res.json();
    return { ok: true, status: res.status, data, error: null };
  } catch (err) {
    return { ok: false, status: 0, data: null, error: err?.message || 'Network error' };
  }
}

export function evaluateHealthOverdue(health, nowMs = Date.now()) {
  if (!health || typeof health !== 'object' || !health.generated_at) {
    return { overdue: true, age_seconds: null, threshold_seconds: 1800 };
  }
  const interval = Number(health.scheduler_interval_seconds) || 900;
  const threshold = interval * 2;
  const genMs = parseUtcMs(health.generated_at);
  if (!Number.isFinite(genMs)) {
    return { overdue: true, age_seconds: null, threshold_seconds: threshold };
  }
  const ageSeconds = Math.round((nowMs - genMs) / 1000);
  return {
    overdue: ageSeconds > threshold,
    age_seconds: ageSeconds,
    threshold_seconds: threshold,
  };
}

