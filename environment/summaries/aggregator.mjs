/**
 * Reproducible WeatherLink summary aggregator (#134).
 * Consumes ONLY store.range() from #133 (zero Davis client dependency).
 * Produces #138-compliant hourly, daily, and monthly derived summaries
 * with America/New_York DST-safe calendar labels over exact (start, end] UTC bounds.
 */

import { formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';

export const CALCULATION_VERSION = 'weatherlink-summary-v1.0.0';
export const DEFAULT_PARENT_EDITION = 'weather.history-harbor@2026-12-15.1';
export const SUMMARY_DATASET = 'weather.summary-harbor';
export const SUMMARY_EDITION = '2026-12-15.1';
export const ATTRIBUTION = 'Town of Provincetown via Davis WeatherLink';

const NY_PARTS_FMT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
  timeZoneName: 'short',
});

export function easternParts(utcMs) {
  const parts = {};
  for (const p of NY_PARTS_FMT.formatToParts(new Date(utcMs))) {
    if (p.type !== 'literal') parts[p.type] = p.value;
  }
  const tzShort = parts.timeZoneName === 'EDT' ? 'EDT' : 'EST';
  const offset = tzShort === 'EDT' ? '-04:00' : '-05:00';
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    yearMonth: `${parts.year}-${parts.month}`,
    hour: Number(parts.hour),
    minute: Number(parts.minute),
    tzShort,
    offset,
    hourLabel: `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute} ${tzShort} (${offset})`,
  };
}

export function easternDayStartMs(dateStr) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr || ''));
  if (!m) throw new Error(`Invalid Eastern date ${String(dateStr)}; expected YYYY-MM-DD`);
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const d = Number(m[3]);
  // Midnight Eastern is always either 04:00Z (EDT) or 05:00Z (EST).
  const candidateEdt = Date.UTC(y, mo - 1, d, 4, 0, 0);
  const p = easternParts(candidateEdt);
  if (p.date === dateStr && p.hour === 0 && p.minute === 0) {
    return candidateEdt;
  }
  return Date.UTC(y, mo - 1, d, 5, 0, 0);
}

export function nextDateStr(dateStr) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateStr);
  const nextUtc = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + 1));
  return nextUtc.toISOString().slice(0, 10);
}

export function easternDayWindowUtc(dateStr) {
  const startMs = easternDayStartMs(dateStr);
  const endMs = easternDayStartMs(nextDateStr(dateStr));
  return {
    period_kind: 'daily',
    period_label_eastern: dateStr,
    window_start_utc: formatUtcIso(startMs),
    window_end_utc: formatUtcIso(endMs),
    duration_seconds: Math.round((endMs - startMs) / 1000),
  };
}

export function easternMonthWindowUtc(yearMonth) {
  const m = /^(\d{4})-(\d{2})$/.exec(String(yearMonth || ''));
  if (!m) throw new Error(`Invalid yearMonth ${String(yearMonth)}; expected YYYY-MM`);
  const y = Number(m[1]);
  const mo = Number(m[2]);
  const firstDate = `${yearMonth}-01`;
  const ny = mo === 12 ? y + 1 : y;
  const nmo = mo === 12 ? 1 : mo + 1;
  const nextFirstDate = `${String(ny).padStart(4, '0')}-${String(nmo).padStart(2, '0')}-01`;
  const startMs = easternDayStartMs(firstDate);
  const endMs = easternDayStartMs(nextFirstDate);
  return {
    period_kind: 'monthly',
    period_label_eastern: yearMonth,
    window_start_utc: formatUtcIso(startMs),
    window_end_utc: formatUtcIso(endMs),
    duration_seconds: Math.round((endMs - startMs) / 1000),
  };
}

export function easternHoursInDay(dateStr) {
  const day = easternDayWindowUtc(dateStr);
  const startMs = parseUtcMs(day.window_start_utc);
  const endMs = parseUtcMs(day.window_end_utc);
  const hours = [];
  for (let ms = startMs; ms < endMs; ms += 3600 * 1000) {
    const info = easternParts(ms);
    hours.push({
      period_kind: 'hourly',
      period_label_eastern: info.hourLabel,
      window_start_utc: formatUtcIso(ms),
      window_end_utc: formatUtcIso(ms + 3600 * 1000),
      duration_seconds: 3600,
    });
  }
  return hours;
}

/**
 * Helper for cumulative rain series when a station resets daily rain at 00:00 local:
 * never sum raw cumulative counters across rows; sum only non-negative deltas and post-reset totals.
 */
export function computeRainFromCumulativeWithResets(counters) {
  if (!Array.isArray(counters) || counters.length === 0) return null;
  let total = 0;
  let prev = null;
  let sawValid = false;
  for (const val of counters) {
    if (val === null || val === undefined || !Number.isFinite(val)) continue;
    if (prev === null) {
      total += val;
      sawValid = true;
    } else if (val >= prev) {
      total += val - prev;
    } else {
      // Counter reset (e.g. midnight local rollover): post-reset value is new accumulation
      total += val;
    }
    prev = val;
  }
  return sawValid ? Number(total.toFixed(4)) : null;
}

export function circularMeanDeg(samples) {
  // samples: [{ deg, weight }]
  let sumX = 0;
  let sumY = 0;
  let totalWeight = 0;
  for (const { deg, weight } of samples) {
    if (deg === null || deg === undefined || !Number.isFinite(deg)) continue;
    const w = Number.isFinite(weight) && weight > 0 ? weight : 0;
    if (w <= 0) continue;
    const rad = (deg * Math.PI) / 180;
    sumX += Math.sin(rad) * w;
    sumY += Math.cos(rad) * w;
    totalWeight += w;
  }
  if (totalWeight <= 0 || (Math.abs(sumX) < 1e-9 && Math.abs(sumY) < 1e-9)) {
    return null;
  }
  let degMean = (Math.atan2(sumX, sumY) * 180) / Math.PI;
  degMean = ((degMean % 360) + 360) % 360;
  return Number(degMean.toFixed(1));
}

function roundOrNull(val, decimals = 3) {
  if (val === null || val === undefined || !Number.isFinite(val)) return null;
  return Number(val.toFixed(decimals));
}

async function fetchAllArchiveRows({ store, station, startUtc, endUtc, pageLimit = 500 }) {
  const rows = [];
  let cursor = null;
  let lastCoverage = null;
  do {
    const page = await store.range({
      station,
      start: startUtc,
      end: endUtc,
      kind: 'archive',
      cursor,
      limit: pageLimit,
      includeWithdrawn: false,
    });
    for (const r of page.rows || []) {
      // Never mix snapshots, local samples, summaries, or synthetic rows into archive aggregations
      if (r.kind !== 'archive' || r.withdrawn) continue;
      rows.push(r);
    }
    lastCoverage = page.coverage || null;
    cursor = page.next_cursor || null;
  } while (cursor);
  return { rows, storeCoverage: lastCoverage };
}

function measureCoverage(durationS, sensorRows, predicateFn, defaultStepS = 300) {
  // Use actual interval_s observed on the sensor rows when available so sensors with different
  // reporting windows (e.g., 300s vs 900s) compute accurate expected counts.
  const positiveIntervals = sensorRows
    .map(r => Number(r.interval_s))
    .filter(n => Number.isInteger(n) && n > 0);
  const stepS = positiveIntervals.length > 0
    ? positiveIntervals.reduce((a, b) => Math.min(a, b), Infinity)
    : defaultStepS;
  const expected = Math.max(0, Math.floor(durationS / stepS));
  const observed = sensorRows.filter(predicateFn).length;
  const ratio = expected > 0 ? Number(Math.min(1, observed / expected).toFixed(4)) : observed > 0 ? 1 : 0;
  return { expected_count: expected, observed_count: observed, completeness_ratio: ratio, cadence_s: stepS };
}

function detectSensorGaps(sensorRows, defaultStepS = 300) {
  const times = Array.from(new Set(sensorRows.map(r => parseUtcMs(r.observed_at)))).sort((a, b) => a - b);
  const gaps = [];
  for (let i = 1; i < times.length; i += 1) {
    const prevRow = sensorRows.find(r => parseUtcMs(r.observed_at) === times[i]);
    const stepS = Number(prevRow?.interval_s) > 0 ? Number(prevRow.interval_s) : defaultStepS;
    const diffS = Math.floor((times[i] - times[i - 1]) / 1000);
    if (diffS > stepS) {
      const missing = Math.floor(diffS / stepS) - 1;
      if (missing >= 1) {
        gaps.push({
          start: formatUtcIso(times[i - 1]),
          end: formatUtcIso(times[i]),
          missing_intervals: missing,
          reason: 'missing_archive_intervals',
        });
      }
    }
  }
  return gaps;
}

export async function buildPeriodSummary({
  store,
  station = 'harbor-weather',
  periodKind,
  periodLabelEastern,
  windowStartUtc,
  windowEndUtc,
  parentEdition = DEFAULT_PARENT_EDITION,
  calculationVersion = CALCULATION_VERSION,
  edition = SUMMARY_EDITION,
  pageLimit = 500,
  minCompletenessForRelease = 0.0,
  synthetic = false,
  attribution = ATTRIBUTION,
} = {}) {
  const startMs = parseUtcMs(windowStartUtc);
  const endMs = parseUtcMs(windowEndUtc);
  if (endMs <= startMs) throw new Error('Summary windowEndUtc must be > windowStartUtc');
  const durationS = Math.round((endMs - startMs) / 1000);

  const { rows } = await fetchAllArchiveRows({
    store,
    station,
    startUtc: windowStartUtc,
    endUtc: windowEndUtc,
    pageLimit,
  });

  const outdoorRows = rows.filter(r => r.sensor === 'outdoor');
  const barRows = rows.filter(r => r.sensor === 'barometer');

  // Wind speed & vector-mean direction
  const windSpeedCov = measureCoverage(durationS, outdoorRows, r => r.values?.wind_speed_kt != null);
  let weightedSpeedSum = 0;
  let weightSpeedTotal = 0;
  const dirSamples = [];
  let calmIntervals = 0;
  let nonCalmDirMissing = false;
  for (const r of outdoorRows) {
    const ws = r.values?.wind_speed_kt;
    const w = Number(r.interval_s) > 0 ? Number(r.interval_s) : 300;
    if (ws != null) {
      weightedSpeedSum += ws * w;
      weightSpeedTotal += w;
      if (ws === 0) {
        calmIntervals += 1;
      } else {
        const wd = r.values?.wind_from_deg_true;
        if (wd != null) {
          dirSamples.push({ deg: wd, weight: ws * w });
        } else {
          nonCalmDirMissing = true;
        }
      }
    }
  }
  const windSpeedMeanKt = weightSpeedTotal > 0 ? roundOrNull(weightedSpeedSum / weightSpeedTotal, 3) : null;
  const isAllCalm = windSpeedCov.observed_count > 0 && calmIntervals === windSpeedCov.observed_count;
  const windDirDeg = isAllCalm ? null : circularMeanDeg(dirSamples);
  const windState =
    windSpeedCov.observed_count === 0
      ? 'unknown'
      : isAllCalm
        ? 'calm'
        : windSpeedCov.completeness_ratio < 1 || nonCalmDirMissing
          ? 'partial'
          : 'ok';

  // Peak wind gust with actual interval bounds
  const gustCov = measureCoverage(durationS, outdoorRows, r => r.values?.wind_gust_kt != null);
  let peakGust = null;
  let peakGustRow = null;
  for (const r of outdoorRows) {
    const g = r.values?.wind_gust_kt;
    if (g != null && (peakGust === null || g > peakGust)) {
      peakGust = g;
      peakGustRow = r;
    }
  }
  const gustState =
    gustCov.observed_count === 0
      ? 'unknown'
      : peakGust === 0
        ? 'calm'
        : gustCov.completeness_ratio < 1
          ? 'partial'
          : 'ok';

  // Temperature range & interval-weighted mean
  const tempCov = measureCoverage(
    durationS,
    outdoorRows,
    r => r.values?.temp_f != null || r.values?.temp_lo_f != null || r.values?.temp_hi_f != null
  );
  let tempMin = null;
  let tempMax = null;
  let tempMinAt = null;
  let tempMaxAt = null;
  let tempWSum = 0;
  let tempWTotal = 0;
  for (const r of outdoorRows) {
    const tAvg = r.values?.temp_f;
    const tLo = r.values?.temp_lo_f ?? tAvg;
    const tHi = r.values?.temp_hi_f ?? tAvg;
    if (tLo != null && (tempMin === null || tLo < tempMin)) {
      tempMin = tLo;
      tempMinAt = r.observed_at;
    }
    if (tHi != null && (tempMax === null || tHi > tempMax)) {
      tempMax = tHi;
      tempMaxAt = r.observed_at;
    }
    if (tAvg != null) {
      const w = Number(r.interval_s) > 0 ? Number(r.interval_s) : 300;
      tempWSum += tAvg * w;
      tempWTotal += w;
    }
  }
  const tempState =
    tempCov.observed_count === 0 ? 'unknown' : tempCov.completeness_ratio < 1 ? 'partial' : 'ok';

  // Rainfall total strictly from archive rain_in increments (never adding current cumulative counters)
  const rainCov = measureCoverage(durationS, outdoorRows, r => r.values?.rain_in != null);
  let rainSum = 0;
  for (const r of outdoorRows) {
    if (r.values?.rain_in != null) rainSum += Number(r.values.rain_in);
  }
  const rainTotalIn = rainCov.observed_count > 0 ? roundOrNull(rainSum, 4) : null;
  const rainState =
    rainCov.observed_count === 0
      ? 'unknown'
      : rainTotalIn === 0
        ? rainCov.completeness_ratio < 1
          ? 'partial'
          : 'zero'
        : rainCov.completeness_ratio < 1
          ? 'partial'
          : 'ok';

  // Barometric pressure minimum (separate barometer sensor reporting window)
  const barCov = measureCoverage(durationS, barRows, r => r.values?.bar_sea_level_inhg != null);
  let barMinInhg = null;
  let barMinHpa = null;
  let barMinAt = null;
  for (const r of barRows) {
    const pIn = r.values?.bar_sea_level_inhg;
    if (pIn != null && (barMinInhg === null || pIn < barMinInhg)) {
      barMinInhg = pIn;
      barMinHpa = r.values?.bar_sea_level_hpa ?? null;
      barMinAt = r.observed_at;
    }
  }
  const barState =
    barCov.observed_count === 0 ? 'unknown' : barCov.completeness_ratio < 1 ? 'partial' : 'ok';

  const outdoorGaps = detectSensorGaps(outdoorRows);
  const barGaps = detectSensorGaps(barRows);
  const allGaps = [...outdoorGaps, ...barGaps].sort((a, b) => a.start.localeCompare(b.start));

  const revNums = rows.map(r => Number(r.revision_num || 1));
  const revTimes = rows
    .map(r => r.provider_revised_at)
    .filter(Boolean)
    .sort();
  const anyPartialQuality = rows.some(r => r.quality === 'partial' || r.quality === 'provisional');
  const maxObsRatio = Math.max(
    windSpeedCov.completeness_ratio,
    tempCov.completeness_ratio,
    barCov.completeness_ratio
  );
  const withheld = rows.length === 0 || maxObsRatio < minCompletenessForRelease;
  const summaryQuality =
    rows.length === 0
      ? 'unknown'
      : withheld
        ? 'withheld'
        : outdoorGaps.length > 0 || barGaps.length > 0 || anyPartialQuality || windSpeedCov.completeness_ratio < 1
          ? 'partial'
          : 'ok';

  return {
    version: 1,
    dataset: SUMMARY_DATASET,
    edition,
    parent_edition: parentEdition,
    calculation_version: calculationVersion,
    station,
    source: rows[0]?.source || 'weatherlink',
    period_kind: periodKind,
    period_label_eastern: periodLabelEastern,
    window_start_utc: formatUtcIso(startMs),
    window_end_utc: formatUtcIso(endMs),
    metrics: {
      wind_speed_mean_kt: windSpeedMeanKt,
      wind_dir_vector_mean_deg_true: windDirDeg,
      wind_gust_max_kt: peakGust !== null ? roundOrNull(peakGust, 3) : null,
      wind_gust_max_at_utc: peakGustRow?.observed_at ?? null,
      wind_gust_window_start_utc: peakGustRow?.window_start_at ?? null,
      wind_gust_window_end_utc: peakGustRow?.window_end_at ?? null,
      wind_gust_dir_deg_true: peakGustRow?.values?.wind_gust_from_deg_true ?? null,
      temp_min_f: roundOrNull(tempMin, 2),
      temp_min_at_utc: tempMinAt,
      temp_max_f: roundOrNull(tempMax, 2),
      temp_max_at_utc: tempMaxAt,
      temp_mean_f: tempWTotal > 0 ? roundOrNull(tempWSum / tempWTotal, 2) : null,
      bar_sea_level_min_inhg: roundOrNull(barMinInhg, 3),
      bar_sea_level_min_hpa: roundOrNull(barMinHpa, 2),
      bar_sea_level_min_at_utc: barMinAt,
      rain_total_in: rainTotalIn,
      measure_states: {
        wind: windState,
        wind_gust: gustState,
        temperature: tempState,
        pressure: barState,
        rain: rainState,
      },
    },
    units: {
      wind_speed_mean_kt: 'kn',
      wind_dir_vector_mean_deg_true: 'deg_true',
      wind_gust_max_kt: 'kn',
      temp_min_f: 'degF',
      temp_max_f: 'degF',
      temp_mean_f: 'degF',
      bar_sea_level_min_inhg: 'inHg',
      bar_sea_level_min_hpa: 'hPa',
      rain_total_in: 'in',
    },
    vertical_reference: null,
    coverage: {
      total_archive_rows: rows.length,
      per_measure: {
        wind_speed_kt: windSpeedCov,
        wind_gust_kt: gustCov,
        temp_f: tempCov,
        rain_in: rainCov,
        bar_sea_level_inhg: barCov,
      },
    },
    gaps: allGaps,
    quality: summaryQuality,
    input_revisions: {
      parent_history_edition: parentEdition,
      row_count: rows.length,
      min_revision: revNums.length ? Math.min(...revNums) : 0,
      max_revision: revNums.length ? Math.max(...revNums) : 0,
      latest_revised_at: revTimes.length ? revTimes[revTimes.length - 1] : null,
    },
    withheld,
    withheld_reason: withheld
      ? rows.length === 0
        ? 'No accepted archive observations in window'
        : `Observed coverage ${maxObsRatio} below release threshold ${minCompletenessForRelease}`
      : null,
    synthetic: rows.some(r => Boolean(r.synthetic)) || Boolean(synthetic),
    attribution,
  };
}

export async function summarizeDayWithHours({ store, station = 'harbor-weather', dateStr, ...opts }) {
  const dayWin = easternDayWindowUtc(dateStr);
  const hourWins = easternHoursInDay(dateStr);
  const daily = await buildPeriodSummary({
    store,
    station,
    periodKind: dayWin.period_kind,
    periodLabelEastern: dayWin.period_label_eastern,
    windowStartUtc: dayWin.window_start_utc,
    windowEndUtc: dayWin.window_end_utc,
    ...opts,
  });
  const hourly = [];
  for (const h of hourWins) {
    hourly.push(
      await buildPeriodSummary({
        store,
        station,
        periodKind: h.period_kind,
        periodLabelEastern: h.period_label_eastern,
        windowStartUtc: h.window_start_utc,
        windowEndUtc: h.window_end_utc,
        ...opts,
      })
    );
  }
  return { daily, hourly };
}

export async function summarizeMonth({ store, station = 'harbor-weather', yearMonth, ...opts }) {
  const win = easternMonthWindowUtc(yearMonth);
  return buildPeriodSummary({
    store,
    station,
    periodKind: win.period_kind,
    periodLabelEastern: win.period_label_eastern,
    windowStartUtc: win.window_start_utc,
    windowEndUtc: win.window_end_utc,
    ...opts,
  });
}

/**
 * Recompute hourly, daily, and monthly summaries intersecting affected_ranges returned by putBatch().
 */
export async function recomputeAffectedPeriods({ store, station = 'harbor-weather', affectedRanges = [], ...opts }) {
  const dayDates = new Set();
  const monthKeys = new Set();
  const hourStarts = new Map();

  for (const r of affectedRanges) {
    if (r.station && r.station !== station) continue;
    const minMs = parseUtcMs(r.min_observed_at);
    const maxMs = parseUtcMs(r.max_observed_at);
    const firstHourStart = Math.floor(Math.max(0, minMs - 1) / 3600000) * 3600000;
    const lastHourStart = Math.floor(Math.max(0, maxMs - 1) / 3600000) * 3600000;
    for (let ms = firstHourStart; ms <= lastHourStart; ms += 3600000) {
      const p = easternParts(ms);
      dayDates.add(p.date);
      monthKeys.add(p.yearMonth);
      hourStarts.set(ms, p.hourLabel);
    }
  }

  const hourly = [];
  for (const [ms, label] of Array.from(hourStarts.entries()).sort(([a], [b]) => a - b)) {
    hourly.push(
      await buildPeriodSummary({
        store,
        station,
        periodKind: 'hourly',
        periodLabelEastern: label,
        windowStartUtc: formatUtcIso(ms),
        windowEndUtc: formatUtcIso(ms + 3600 * 1000),
        ...opts,
      })
    );
  }

  const daily = [];
  for (const dateStr of Array.from(dayDates).sort()) {
    const win = easternDayWindowUtc(dateStr);
    daily.push(
      await buildPeriodSummary({
        store,
        station,
        periodKind: 'daily',
        periodLabelEastern: win.period_label_eastern,
        windowStartUtc: win.window_start_utc,
        windowEndUtc: win.window_end_utc,
        ...opts,
      })
    );
  }

  const monthly = [];
  for (const ym of Array.from(monthKeys).sort()) {
    monthly.push(await summarizeMonth({ store, station, yearMonth: ym, ...opts }));
  }

  return { hourly, daily, monthly };
}
