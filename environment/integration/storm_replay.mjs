/**
 * Catalog-discovery WeatherLink storm replay aligned with KPVC, NOAA PVHM3 (MLLW), and astronomical tides (#135).
 */

import { formatUtcIso, parseUtcMs } from '../../observations/contract.mjs';

function easternLabel(utcIso) {
  const dt = new Date(parseUtcMs(utcIso));
  const fmt = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZoneName: 'short',
  });
  const p = Object.fromEntries(fmt.formatToParts(dt).map(x => [x.type, x.value]));
  const tz = p.timeZoneName === 'EDT' ? 'EDT (-04:00)' : 'EST (-05:00)';
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} ${tz}`;
}

export async function runWeatherLinkStormReplay({
  router,
  station = 'harbor-weather',
  startIso,
  endIso,
  kpvcSeries = [],
  pvhm3Series = [],
  coopsAstronomicalSeries = [],
}) {
  // 1. Always start from catalog discovery
  const disc = await router.handle(`/v1/environment/stations/${station}`);
  if (disc.status !== 200) {
    throw new Error(`Discovery failed for ${station}: HTTP ${disc.status}`);
  }
  const histRoute = disc.body.links.history;
  if (!histRoute) {
    throw new Error(`Station ${station} is metadata-only candidate; live/history storm replay blocked pending credentials`);
  }

  // 2. Fetch WeatherLink intervals from Town archive endpoint (zero upstream calls)
  const histRes = await router.handle(histRoute, { query: { start: startIso, end: endIso, limit: '500' } });
  if (histRes.status !== 200) {
    throw new Error(`History read failed for ${station}: HTTP ${histRes.status}`);
  }

  const kpvcByTs = new Map(kpvcSeries.map(r => [formatUtcIso(parseUtcMs(r.observed_at)), r]));
  const pvhm3ByTs = new Map(pvhm3Series.map(r => [formatUtcIso(parseUtcMs(r.observed_at)), r]));
  const astroByTs = new Map(coopsAstronomicalSeries.map(r => [formatUtcIso(parseUtcMs(r.observed_at)), r]));

  const timeline = histRes.body.rows.map(row => {
    const ts = formatUtcIso(parseUtcMs(row.observed_at));
    const kpvc = kpvcByTs.get(ts) || null;
    const pvhm3 = pvhm3ByTs.get(ts) || null;
    const astro = astroByTs.get(ts) || null;
    return {
      utc: ts,
      eastern: easternLabel(ts),
      weatherlink: {
        native_time: row.observed_at,
        synthetic: Boolean(disc.body.synthetic || row.synthetic),
        values: row.values,
        units: row.units,
      },
      kpvc_nws: kpvc ? { native_time: kpvc.observed_at, values: kpvc.values } : null,
      noaa_pvhm3_mllw: pvhm3 ? { native_time: pvhm3.observed_at, stage_ft: pvhm3.stage_ft_mllw, datum: 'MLLW' } : null,
      coops_8446121_astro_mllw: astro ? { native_time: astro.observed_at, predicted_ft: astro.predicted_ft_mllw, datum: 'MLLW' } : null,
    };
  });

  return {
    version: 1,
    station,
    discovery_url: `/v1/environment/stations/${station}`,
    window: { start: startIso, end: endIso },
    gaps: histRes.body.coverage?.gaps || [],
    datum_separation: {
      weatherlink: 'Surface meteorological units (kn, deg_true, degF, inHg, hPa, in)',
      noaa_marine_reference: 'NOAA PVHM3 & CO-OPS 8446121 strictly ft MLLW (1983-2001 NTDE)',
    },
    timeline,
  };
}
