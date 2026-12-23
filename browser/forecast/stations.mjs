// V6 public station contract. Each result is independent of model publication.
import { buildCoopsUrl, PVHM3_STAGEFLOW_URL } from './forecast-client.mjs';

const site = 'USGS-420259070105600';
const series = '5a8911f1ef0b473dbbb3e5f0ea5618b5';
const iso = ms => new Date(ms).toISOString();
function utc(s) {
  if (typeof s !== 'string' ||
      !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(s)) return NaN;
  // Date.parse normalizes e.g. February 30 into March. Check the provider's
  // calendar day before applying its offset.
  const day = s.slice(0, 10);
  const midnight = Date.parse(day + 'T00:00:00Z');
  return Number.isFinite(midnight) && iso(midnight).startsWith(day) ? Date.parse(s) : NaN;
}
const mllw = { units: 'ft', datum: 'MLLW', epoch: '1983-2001' };

export function stationUrls(now = Date.now()) {
  const query = new URLSearchParams({
    monitoring_location_id: site, parameter_code: '00065', statistic_id: '00011',
    datetime: iso(now - 3600000) + '/' + iso(now), limit: '500', f: 'json',
  });
  return {
    pvhm3: PVHM3_STAGEFLOW_URL,
    coops: buildCoopsUrl(now),
    usgs: 'https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items?' + query,
    kpvc: 'https://api.weather.gov/stations/KPVC/observations/latest',
  };
}

function number(raw) {
  if (typeof raw === 'string' && /^-?\d+(\.\d+)?$/.test(raw)) raw = Number(raw);
  return Number.isFinite(raw) && raw > -900 ? raw : null;
}

// Keep gaps explicit. An invalid latest report must not revive an older reading.
function point(time, raw, quality) {
  return { time: utc(time), value: number(raw), quality };
}

function stage(section) {
  if (section?.synthetic || section?.primaryUnits !== 'ft' || section.primaryName !== 'Tide Height' ||
      !Array.isArray(section.data)) return [];
  return section.data.map(row => point(row?.validTime, row?.synthetic ? null : row?.primary, null));
}

function pier(response) {
  const features = response?.features;
  // A partial page cannot establish the latest reading. Never follow an
  // arbitrary provider link from this bounded, signed-out live query.
  if (!Array.isArray(features) ||
      (Array.isArray(response.links) && response.links.some(link => link?.rel === 'next'))) return [];
  return features.map(feature => {
    const p = feature?.properties;
    if (p?.monitoring_location_id !== site || p.time_series_id !== series ||
        p.parameter_code !== '00065' || p.statistic_id !== '00011' ||
        p.unit_of_measure !== 'ft' || p.synthetic || feature.synthetic) return point(p?.time, null, null);
    const valid = ['Approved', 'Provisional'].includes(p.approval_status);
    return point(p.time, valid ? p.value : null,
      { approval: p.approval_status, qualifier: p.qualifier ?? null });
  });
}

function wind(p) {
  if (p?.synthetic || p?.station !== 'https://api.weather.gov/stations/KPVC') return [];
  const read = (field, unit, max = Infinity) => {
    const value = number(field?.value);
    return !field?.synthetic && field?.unitCode === unit && field.qualityControl === 'V' &&
      value !== null && value >= 0 && value <= max ? value : null;
  };
  const speed = read(p.windSpeed, 'wmoUnit:km_h-1');
  const direction = read(p.windDirection, 'wmoUnit:degree_(angle)', 360);
  const gust = read(p.windGust, 'wmoUnit:km_h-1');
  const quality = { speed: p.windSpeed?.qualityControl, direction: p.windDirection?.qualityControl,
    gust: p.windGust?.qualityControl };
  return [{ ...point(p.timestamp, speed, quality), direction, gust }];
}

export function stationReadings({ pvhm3, coops, usgs, kpvc }, fetchedAt, now = Date.now()) {
  if (!Number.isFinite(now)) throw new TypeError('Expected a finite UTC clock');
  if (pvhm3?.synthetic) pvhm3 = null;
  if (coops?.synthetic) coops = null;
  if (usgs?.synthetic) usgs = null;
  if (kpvc?.synthetic) kpvc = null;

  function result(station, kind, metadata, rows, seconds, reference) {
    const base = { station, kind, ...metadata };
    if (!rows.length || rows.some(row => !Number.isFinite(row.time))) {
      return { ...base, status: 'missing', points: [] };
    }
    // Compare UTC instants, including equivalent timestamps with different
    // offsets. Conflicting values or flags leave a gap regardless of order.
    const samples = [];
    for (const row of rows.sort((a, b) => a.time - b.time)) {
      const prior = samples.at(-1);
      if (prior?.time !== row.time) samples.push(row);
      else if (prior.value !== row.value || JSON.stringify(prior.quality) !== JSON.stringify(row.quality)) {
        samples[samples.length - 1] = { time: row.time, value: null, quality: null };
      }
    }
    const last = samples.at(-1);
    const stamp = kind === 'observation' ? last?.time : reference;
    if (!Number.isFinite(stamp)) return { ...base, status: 'missing', points: [] };
    const expiry = stamp + seconds * 1000;
    let status = 'fresh';
    if (stamp > now + 300000) status = 'clock_skew';
    else if (now >= expiry || (kind !== 'observation' && last.time < now)) status = 'stale';
    else if (kind === 'observation' ? last.value === null :
      !samples.some(p => p.time >= now && p.value !== null)) status = 'missing';
    const points = status !== 'fresh' ? [] : samples.map(({ time, ...p }) => ({ ...p, valid_at: iso(time) }));
    return { ...base, status, reference_at: iso(stamp), expires_at: iso(expiry), points };
  }

  const tides = Array.isArray(coops?.predictions) ? coops.predictions.map(p =>
    point(typeof p?.t === 'string' ? p.t.replace(' ', 'T') + ':00Z' : null, p?.synthetic ? null : p?.v, null)) : [];
  return {
    'water.observed': result('PVHM3', 'observation', mllw, stage(pvhm3?.observed), 1200),
    'water.forecast': result('PVHM3', 'forecast', mllw, stage(pvhm3?.forecast), 21600,
      utc(pvhm3?.forecast?.issuedTime)),
    'water.astronomical': result('8446121', 'astronomical', mllw, tides, 86400, fetchedAt),
    'water.observed-usgs-macmillan': result(site, 'observation',
      { units: 'ft', datum: 'NAVD88', epoch: '1988' }, pier(usgs), 1200),
    'wind.observed': result('KPVC', 'observation',
      { units: 'km/h', direction_units: 'degrees', datum: null }, wind(kpvc?.properties), 5400),
  };
}

export async function fetchStations(fetchFn = fetch) {
  const start = Date.now();
  const entries = await Promise.all(Object.entries(stationUrls(start)).map(async ([key, url]) => {
    try {
      const response = await fetchFn(url, { credentials: 'omit', mode: 'cors',
        cache: 'no-store', signal: AbortSignal.timeout(12000) });
      if (response.ok) return [key, await response.json()];
    } catch {
      // Browser CORS failures, timeouts and invalid JSON affect only this station.
    }
    return [key, null];
  }));
  return stationReadings(Object.fromEntries(entries), start);
}
