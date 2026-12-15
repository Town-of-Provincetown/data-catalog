import {
  COOPS_DATAGETTER_URL,
  PVHM3_STAGEFLOW_URL,
  REGIONS,
  alignWaterAtCursor,
  buildCoopsUrl,
  buildUtcWindowTicks,
  evaluateHealthOverdue,
  evaluateLayerAtCursor,
  fetchJsonSafe,
  formatEasternTime,
  formatUtcIso,
  parseCoopsPredictions,
  parsePvhm3Stageflow,
} from './forecast-client.mjs';

const state = {
  region: 'harbor',
  station: 'macmillan_pier',
  windowHours: 24,
  cursorIndex: 0,
  ticks: null,
  catalogIndex: null,
  health: null,
  manifests: {},
  subsets: {},
  selectedModels: { wind: '', waves: '', pressure: '' },
  pvhm3: null,
  coops: null,
  mode: new URLSearchParams(window.location.search).get('mode') || 'live',
};

const els = {
  banner: document.getElementById('mode-banner'),
  region: document.getElementById('select-region'),
  station: document.getElementById('select-station'),
  slider: document.getElementById('cursor-slider'),
  etLabel: document.getElementById('cursor-et-label'),
  utcLabel: document.getElementById('cursor-utc-label'),
  cursorMeta: document.getElementById('cursor-meta'),
  windSel: document.getElementById('select-wind-model'),
  waveSel: document.getElementById('select-wave-model'),
  pressureSel: document.getElementById('select-pressure-model'),
  windBody: document.getElementById('wind-body'),
  wavesBody: document.getElementById('waves-body'),
  pressureBody: document.getElementById('pressure-body'),
  waterBody: document.getElementById('water-body'),
  opsHealthDetails: document.getElementById('ops-health-details'),
  coverageDetails: document.getElementById('coverage-details'),
};

function clearEl(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function addLine(parent, label, value, cls = '') {
  const p = document.createElement('p');
  if (cls) p.className = cls;
  const strong = document.createElement('strong');
  strong.textContent = label + ': ';
  p.appendChild(strong);
  p.appendChild(document.createTextNode(value));
  parent.appendChild(p);
}

function populateModelSelects() {
  const datasets = Object.values(state.catalogIndex?.datasets || {});
  const byLayer = { wind: [], waves: [], pressure: [] };
  for (const ds of datasets) {
    if (byLayer[ds.layer]) byLayer[ds.layer].push(ds);
  }
  const map = { wind: els.windSel, waves: els.waveSel, pressure: els.pressureSel };
  for (const layer of ['wind', 'waves', 'pressure']) {
    const sel = map[layer];
    clearEl(sel);
    if (!byLayer[layer].length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'No published runs';
      sel.appendChild(opt);
      state.selectedModels[layer] = '';
    } else {
      for (const ds of byLayer[layer]) {
        const opt = document.createElement('option');
        opt.value = ds.dataset;
        opt.textContent = ds.model;
        sel.appendChild(opt);
      }
      if (!state.selectedModels[layer] || !byLayer[layer].some(d => d.dataset === state.selectedModels[layer])) {
        state.selectedModels[layer] = byLayer[layer][0].dataset;
      }
      sel.value = state.selectedModels[layer];
    }
  }
}

async function ensureDatasetLoaded(datasetId) {
  if (!datasetId || !state.catalogIndex?.datasets?.[datasetId]) return;
  const meta = state.catalogIndex.datasets[datasetId];
  if (!state.manifests[datasetId]) {
    const mRes = await fetchJsonSafe(fetch, `../data/forecasts/${meta.manifest_path}`);
    if (mRes.ok) state.manifests[datasetId] = mRes.data;
  }
  const manifest = state.manifests[datasetId];
  const subKey = `${datasetId}::${state.region}`;
  if (manifest?.subsets?.[state.region] && !state.subsets[subKey]) {
    const rel = manifest.subsets[state.region].path;
    const sRes = await fetchJsonSafe(fetch, `../data/forecasts/runs/${datasetId}/${manifest.run_id}/${rel}`);
    if (sRes.ok) {
      const data = sRes.data;
      if (state.mode === 'stale') {
        data.expires_at = '2020-01-01T00:00:00Z';
      }
      state.subsets[subKey] = data;
    }
  }
}

function formatPartition(part, emptyNote) {
  if (!part) return emptyNote;
  const height = part.height_ft ?? part.wave_height_ft;
  if (height == null) return emptyNote;
  const period = part.period_s ?? part.wave_period_s;
  const fromDeg = part.from_deg ?? part.wave_from_deg;
  const per = period != null ? ` @ ${period} s` : '';
  const dir = fromDeg != null ? `, ${fromDeg}° true N` : '';
  return `${height} ft${per}${dir}`;
}

function renderLayerCard(container, evalResult, layer) {
  clearEl(container);
  if (state.mode === 'offline') {
    addLine(container, 'Status', 'Offline — upstream catalog unreachable; retaining no stale live claim', 'status-warn');
    return;
  }
  if (!evalResult || evalResult.status === 'missing') {
    addLine(container, 'Status', 'No published operational run available for this layer yet.', 'status-muted');
    return;
  }
  if (evalResult.status === 'expired') {
    addLine(container, 'Status', `REJECTED (expired at ${evalResult.expires_at})`, 'status-error');
    addLine(container, 'Model', `${evalResult.model} (${evalResult.data_kind})`);
    addLine(container, 'Run Time (UTC)', evalResult.run_time || 'Unknown');
    return;
  }
  if (!evalResult.available) {
    addLine(container, 'Status', `Unavailable (${evalResult.reason})`, 'status-warn');
    addLine(container, 'Model', `${evalResult.model} (${evalResult.data_kind})`);
    addLine(container, 'Run Time (UTC)', evalResult.run_time || 'Unknown');
    if (evalResult.coverage?.gaps?.length) {
      addLine(container, 'Coverage Gap', evalResult.coverage.gaps.join('; '));
    }
    return;
  }

  const cur = evalResult.cursor;
  const val = cur.value;
  const stepSec = cur.native_step_seconds ?? evalResult.native_step_seconds ?? 10800;
  addLine(container, 'Data Kind', `${evalResult.data_kind} (synthetic=${String(evalResult.synthetic)})`);
  addLine(container, 'Model / Run', `${evalResult.model} · ${evalResult.run_time}`);
  addLine(container, 'Issued / Expires', `${evalResult.issued_at} / ${evalResult.expires_at}`);
  addLine(
    container,
    'Time Step',
    cur.interpolated
      ? `Interpolated (${cur.method}, native ${stepSec}s between ${cur.bracket_times.join(' & ')})`
      : `Native step (${cur.bracket_times[0]})`
  );

  if (layer === 'wind') {
    const dir = val.calm ? 'Calm (<0.05 m/s)' : `${val.wind_from_deg}° from true N (toward ${val.wind_toward_deg}°)`;
    addLine(container, '10 m Wind', `${val.wind_speed_kt} kt · ${dir}`);
    addLine(container, '10 m Gust', val.wind_gust_kt != null ? `${val.wind_gust_kt} kt` : 'Unavailable at this step');
  } else if (layer === 'waves') {
    addLine(container, 'Total Sea Height', `${val.wave_height_ft} ft`);
    addLine(container, 'Wave Period', val.wave_period_s != null ? `${val.wave_period_s} s (${evalResult.conventions?.period_measure || 'period'})` : 'Unavailable');
    addLine(container, 'Wave Direction', val.wave_from_deg != null ? `${val.wave_from_deg}° (${evalResult.conventions?.bearing_convention || 'from true N'})` : 'Unavailable');
    const partitionsAvail = evalResult.conventions?.partitions_available || {};
    addLine(
      container,
      'Wind Waves',
      formatPartition(val.wind_waves, partitionsAvail.wind_waves === false ? 'Not published in ECMWF WAM Open Data' : 'Unavailable')
    );
    addLine(
      container,
      'Primary Swell',
      formatPartition(val.swell, partitionsAvail.swell === false ? 'Not published in ECMWF WAM Open Data' : 'None / pure wind sea')
    );
    addLine(
      container,
      'Coastal Limit',
      'Regional 0.16°–0.25° grid; does not resolve Provincetown Harbor breakwater shelter or add to tide/surge.',
      'status-muted'
    );
  } else if (layer === 'pressure') {
    addLine(container, 'MSLP', `${val.mslp_hpa} hPa (${val.mslp_inhg} inHg)`);
    if (val.delta_3h_hpa != null) {
      const signHpa = val.delta_3h_hpa > 0 ? '+' : '';
      const signInhg = val.delta_3h_inhg > 0 ? '+' : '';
      addLine(
        container,
        '3-Hour Change',
        `${signHpa}${val.delta_3h_hpa} hPa (${signInhg}${val.delta_3h_inhg} inHg) · ${val.trend}`
      );
    } else {
      addLine(container, '3-Hour Change', `Unavailable (${val.change_reason || 'missing 3h history in same run'})`);
    }
    addLine(
      container,
      'Pressure Basis',
      'Mean sea level pressure (distinct from surface/station pressure); PVHM3 tide/surge untouched.',
      'status-muted'
    );
  }
}

function renderWaterCard(water) {
  clearEl(els.waterBody);
  if (state.mode === 'offline') {
    addLine(els.waterBody, 'Status', 'Offline — NOAA PVHM3 & CO-OPS 8446121 unreachable', 'status-warn');
    return;
  }
  addLine(els.waterBody, 'Datum & Units', `${water.datum} (${water.datum_epoch}), ${water.units}`);
  addLine(
    els.waterBody,
    'PVHM3 Observed',
    water.observed_latest
      ? `${water.observed_latest.stage_ft_mllw} ft at ${water.observed_latest.valid_time} (${water.observed_status})`
      : `Unavailable (${water.observed_status})`
  );
  addLine(
    els.waterBody,
    'PVHM3 Forecast',
    water.forecast_stage_ft_mllw != null
      ? `${water.forecast_stage_ft_mllw} ft (${water.forecast_status}, issued ${water.forecast_issued_at || 'Unknown'})`
      : `Unavailable (${water.forecast_status})`
  );
  addLine(
    els.waterBody,
    'CO-OPS 8446121 Tide',
    water.astro_tide_ft_mllw != null ? `${water.astro_tide_ft_mllw} ft (astronomical)` : 'Unavailable'
  );
  addLine(
    els.waterBody,
    'Implied Surge',
    water.surge_ft != null ? `${water.surge_ft} ft (forecast - astronomical)` : 'Unavailable'
  );
  addLine(els.waterBody, 'Preservation Rule', water.note, 'status-muted');
}

function renderOperationalHealth(nowMs) {
  if (!els.opsHealthDetails) return;
  clearEl(els.opsHealthDetails);
  if (state.mode === 'offline' || !state.health) {
    addLine(
      els.opsHealthDetails,
      'Monitor Status',
      state.mode === 'offline'
        ? 'Offline — operational-health.json unreachable'
        : 'operational-health.json not loaded yet; run python -B -m forecast.cli monitor.',
      'status-warn'
    );
    return;
  }
  const s = state.health.summary || {};
  const overdueInfo = evaluateHealthOverdue(state.health, nowMs);
  const summaryCls = overdueInfo.overdue || s.provider_failure > 0 || s.missing_data > 0
    ? 'status-error'
    : (s.stale > 0 || s.warnings > 0)
      ? 'status-warn'
      : '';
  addLine(
    els.opsHealthDetails,
    'Operational Summary',
    `${s.total_feeds || 0} feeds (${s.fresh || 0} fresh, ${s.stale || 0} stale, ${s.provider_failure || 0} provider_failure, ${s.missing_data || 0} missing_data, ${s.overdue || 0} overdue) · snapshot ${state.health.generated_at}${overdueInfo.overdue ? ' [OVERDUE > 30m]' : ''}`,
    summaryCls
  );
  const feeds = Object.values(state.health.feeds || {});
  for (const f of feeds) {
    const cls = f.status === 'provider_failure' || f.status === 'missing_data'
      ? 'status-error'
      : f.status === 'stale' || f.status === 'overdue'
        ? 'status-warn'
        : '';
    const detail = `${f.status} · source=${f.source_time || 'Unknown'} · expires=${f.expires_at || 'Unknown'} · next=${f.next_expected_update}${f.retained_last_good ? ' · retained last good' : ''}${f.failure_reason ? ' · ' + f.failure_reason : ''}`;
    addLine(els.opsHealthDetails, `${f.feed_id} (${f.data_kind})`, detail, cls);
  }
}

function renderAll() {
  const tick = state.ticks.ticks[state.cursorIndex];
  els.etLabel.textContent = `${tick.eastern_label} (${tick.utc_offset})`;
  els.utcLabel.textContent = `UTC: ${tick.utc}`;
  els.cursorMeta.textContent = `View: ${REGIONS[state.region].label} · Window: ${state.windowHours}h · 15-min cursor step ${state.cursorIndex}/${state.ticks.ticks.length - 1}`;

  const nowMs = Date.now();
  const layers = ['wind', 'waves', 'pressure'];
  const bodies = { wind: els.windBody, waves: els.wavesBody, pressure: els.pressureBody };
  const coverages = [];

  for (const layer of layers) {
    const ds = state.selectedModels[layer];
    const manifest = ds ? state.manifests[ds] : null;
    const subset = ds ? state.subsets[`${ds}::${state.region}`] : null;
    const res = state.mode === 'missing'
      ? { status: 'missing', available: false }
      : evaluateLayerAtCursor({ subset, manifest, stationKey: state.station, cursorUtcIso: tick.utc, nowMs });
    renderLayerCard(bodies[layer], res, layer);
    if (manifest) {
      const cov = manifest.coverage?.[state.region];
      coverages.push(`${manifest.model}: ${cov?.status || 'unknown'}${cov?.gaps?.length ? ' (' + cov.gaps.join('; ') + ')' : ''}`);
    }
  }

  const water = state.mode === 'missing'
    ? alignWaterAtCursor(null, null, tick.utc)
    : alignWaterAtCursor(state.pvhm3, state.coops, tick.utc);
  renderWaterCard(water);
  renderOperationalHealth(nowMs);

  clearEl(els.coverageDetails);
  addLine(els.coverageDetails, 'Region Bounds (WGS84)', JSON.stringify(REGIONS[state.region].bbox_wgs84));
  addLine(els.coverageDetails, 'Simulation Separation', state.catalogIndex?.simulations_separate?.note || 'Simulations kept separate from operational datasets.');
  if (coverages.length) {
    for (const c of coverages) addLine(els.coverageDetails, 'Model Coverage', c);
  } else {
    addLine(els.coverageDetails, 'Model Coverage', 'No published V3 model runs loaded yet.');
  }
}

async function refreshAndRender() {
  await Promise.all([
    ensureDatasetLoaded(state.selectedModels.wind),
    ensureDatasetLoaded(state.selectedModels.waves),
    ensureDatasetLoaded(state.selectedModels.pressure),
  ]);
  renderAll();
}

function selectInitialCursorIndex(ticks) {
  const nowMs = Date.now();
  const startMs = Date.parse(ticks.start_utc);
  const stepMs = 15 * 60 * 1000;
  const idx = Math.round((nowMs - startMs) / stepMs);
  if (idx >= 0 && idx < ticks.ticks.length) {
    return idx;
  }
  return Math.min(24, ticks.ticks.length - 1);
}

async function init() {
  const anchorMs = Math.floor(Date.now() / (3600 * 1000)) * 3600 * 1000;
  state.ticks = buildUtcWindowTicks(formatUtcIso(anchorMs), state.windowHours);
  els.slider.max = String(state.ticks.ticks.length - 1);

  if (state.mode !== 'live') {
    els.banner.hidden = false;
    els.banner.textContent = `Diagnostic client mode active (?mode=${state.mode}): testing ${state.mode} handling without presenting synthetic data as live.`;
  }

  const [idxRes, healthRes, pvhm3Res, coopsRes] = await Promise.all([
    fetchJsonSafe(fetch, '../data/forecasts/index.json'),
    fetchJsonSafe(fetch, '../data/operational-health.json'),
    state.mode === 'offline' ? Promise.resolve({ ok: false }) : fetchJsonSafe(fetch, PVHM3_STAGEFLOW_URL),
    state.mode === 'offline' ? Promise.resolve({ ok: false }) : fetchJsonSafe(fetch, buildCoopsUrl()),
  ]);

  if (idxRes.ok) {
    state.catalogIndex = idxRes.data;
    populateModelSelects();
    const firstDataset = Object.values(idxRes.data.datasets || {})[0];
    if (firstDataset?.run_time && state.mode === 'live') {
      state.ticks = buildUtcWindowTicks(firstDataset.run_time, state.windowHours);
      els.slider.max = String(state.ticks.ticks.length - 1);
      state.cursorIndex = selectInitialCursorIndex(state.ticks);
      els.slider.value = String(state.cursorIndex);
    }
  } else if (state.mode === 'live') {
    els.banner.hidden = false;
    els.banner.textContent = 'Forecast catalog index unavailable; displaying NOAA live water feeds only.';
  }

  if (healthRes.ok) state.health = healthRes.data;
  if (pvhm3Res.ok) state.pvhm3 = parsePvhm3Stageflow(pvhm3Res.data);
  if (coopsRes.ok) state.coops = parseCoopsPredictions(coopsRes.data);

  els.region.addEventListener('change', e => {
    state.region = e.target.value;
    refreshAndRender();
  });
  els.station.addEventListener('change', e => {
    state.station = e.target.value;
    renderAll();
  });
  els.slider.addEventListener('input', e => {
    state.cursorIndex = Number(e.target.value) || 0;
    renderAll();
  });
  for (const btn of document.querySelectorAll('.seg-btn')) {
    btn.addEventListener('click', () => {
      for (const b of document.querySelectorAll('.seg-btn')) b.classList.remove('is-active');
      btn.classList.add('is-active');
      state.windowHours = Number(btn.dataset.window);
      const startUtc = state.ticks.start_utc;
      state.ticks = buildUtcWindowTicks(startUtc, state.windowHours);
      state.cursorIndex = Math.min(state.cursorIndex, state.ticks.ticks.length - 1);
      els.slider.max = String(state.ticks.ticks.length - 1);
      els.slider.value = String(state.cursorIndex);
      renderAll();
    });
  }
  for (const [layer, sel] of [['wind', els.windSel], ['waves', els.waveSel], ['pressure', els.pressureSel]]) {
    sel.addEventListener('change', e => {
      state.selectedModels[layer] = e.target.value;
      refreshAndRender();
    });
  }

  await refreshAndRender();
}

init();

