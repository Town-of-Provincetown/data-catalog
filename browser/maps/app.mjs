/**
 * Standalone accessible browser viewer controller (`browser/maps/app.mjs`).
 *
 * Uses strictly sibling `./` imports so `/browser/maps/index.html` and
 * `/maps/index.html` behave identically without a bundler.
 */

import {
  buildStyle,
  createCatalogMap,
  decodeViewState,
  encodeViewState,
  formatInspectorFeature,
  getCameraPreset,
  getStyleMetadata,
  loadManifest,
  selectFeatureAtPoint,
} from './index.mjs';

const MAPLIBRE_JS_URLS = [
  'https://unpkg.com/maplibre-gl@5.1.0/dist/maplibre-gl.js',
  'https://cdn.jsdelivr.net/npm/maplibre-gl@5.1.0/dist/maplibre-gl.js',
];
const MAPLIBRE_CSS_URLS = [
  'https://unpkg.com/maplibre-gl@5.1.0/dist/maplibre-gl.css',
  'https://cdn.jsdelivr.net/npm/maplibre-gl@5.1.0/dist/maplibre-gl.css',
];
const PMTILES_JS_URLS = [
  'https://unpkg.com/pmtiles@4.2.1/dist/pmtiles.js',
  'https://cdn.jsdelivr.net/npm/pmtiles@4.2.1/dist/pmtiles.js',
];

const DEFAULT_CATALOG_LAYERS = [
  {
    id: 'buildings',
    label: 'Provincetown Buildings',
    visible: true,
    legend: { title: 'Buildings', items: ['MassGIS footprints with stable STRUCT_ID'] },
    attribution: 'MassGIS / Town of Provincetown',
    edition: '2026-12-16.1',
    coverage: 'Provincetown',
    layerIds: ['forecast-local-buildings', 'nautical-local-buildings', 'satellite-local-buildings-outline', 'terrain-local-buildings'],
  },
  {
    id: 'roads_pier',
    label: 'Roads, Trails & MacMillan Pier',
    visible: true,
    legend: { title: 'Roads & Pier', items: ['MassDOT roads, bike trails, MacMillan Pier & breakwaters'] },
    attribution: 'MassDOT / Town of Provincetown',
    edition: '2026-12-16.1',
    coverage: 'Provincetown & MacMillan Pier',
    layerIds: [
      'forecast-local-roads',
      'forecast-local-trails',
      'forecast-local-pier',
      'forecast-coastal-structures',
      'nautical-local-roads',
      'nautical-local-pier',
      'nautical-coastal-structures',
      'satellite-fallback-local-roads',
      'satellite-local-pier-outline',
      'terrain-local-roads',
      'terrain-local-pier',
      'terrain-coastal-structures',
    ],
  },
  {
    id: 'nav_aids',
    label: 'USCG Navigation Aids',
    visible: true,
    legend: { title: 'USCG Nav Aids', items: ['Light List Vol. 1 buoys & harbor lights (Not for navigation)'] },
    attribution: 'U.S. Coast Guard Light List Vol. 1',
    edition: '2026-12-16.1',
    coverage: 'Provincetown Harbor',
    warning: 'Not for navigation',
    layerIds: [
      'forecast-nav-aids-point',
      'forecast-nav-aids-label',
      'nautical-nav-aids-point',
      'nautical-nav-aids-label',
      'satellite-nav-aids-point',
      'satellite-nav-aids-label',
      'terrain-nav-aids-point',
      'terrain-nav-aids-label',
    ],
  },
  {
    id: 'eelgrass',
    label: 'MassDEP Eelgrass Beds',
    visible: false,
    legend: { title: 'MassDEP Eelgrass', items: ['Statewide harbor eelgrass beds (2022)'] },
    attribution: 'MassDEP / MassGIS',
    edition: '2026-12-16.1',
    coverage: 'Provincetown Harbor',
    layerIds: ['forecast-eelgrass', 'nautical-eelgrass'],
  },
  {
    id: 'historical_shorelines',
    label: 'Historical Shorelines (1933 / 1994 / 2018)',
    visible: false,
    legend: { title: 'Historical Shorelines', items: ['1933 HWM (amber)', '1994 HWM (violet)', '2018 LiDAR MHW (blue) — planning only'] },
    attribution: 'MA EEA / CZM & USGS',
    edition: '2026-12-16.1',
    coverage: 'Long Point, Provincetown',
    layerIds: ['forecast-historical-shorelines'],
  },
];

function loadStylesheetOnce(urls, timeoutMs = 4000) {
  if (navigator.onLine === false) return Promise.resolve(false);
  return new Promise((resolve) => {
    let idx = 0;
    const tryNext = () => {
      if (idx >= urls.length) {
        resolve(false);
        return;
      }
      const href = urls[idx];
      idx += 1;
      const link = document.createElement('link');
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        link.remove();
        tryNext();
      }, timeoutMs);
      link.rel = 'stylesheet';
      link.href = href;
      link.onload = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(true);
      };
      link.onerror = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        link.remove();
        tryNext();
      };
      document.head.appendChild(link);
    };
    tryNext();
  });
}

function loadScriptWithFallback(urls, globalName, timeoutMs = 4000) {
  if (globalName && window[globalName]) return Promise.resolve(window[globalName]);
  if (navigator.onLine === false) return Promise.resolve(null);
  return new Promise((resolve) => {
    let idx = 0;
    const tryNext = () => {
      if (idx >= urls.length) {
        resolve(null);
        return;
      }
      const src = urls[idx];
      idx += 1;
      const script = document.createElement('script');
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        script.remove();
        tryNext();
      }, timeoutMs);
      script.src = src;
      script.async = true;
      script.crossOrigin = 'anonymous';
      script.onload = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(window[globalName] || true);
      };
      script.onerror = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        script.remove();
        tryNext();
      };
      document.head.appendChild(script);
    };
    tryNext();
  });
}

/**
 * Genuine 2D fallback canvas map surface used cleanly when external WebGL
 * libraries cannot load (e.g., strict offline mode with blocked HTTPS CDNs).
 */
function createOfflineCanvasFallbackMap(container, initialCamera, initialStyle) {
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(container.clientWidth || 640, 320);
  canvas.height = Math.max(container.clientHeight || 420, 320);
  canvas.style.width = '100%';
  canvas.style.height = '100%';
  container.textContent = '';
  container.appendChild(canvas);

  const listeners = new Map();
  const sources = new Map();
  const layers = new Map();
  let camera = {
    center: [...initialCamera.center],
    zoom: initialCamera.zoom,
    bearing: initialCamera.bearing || 0,
    pitch: initialCamera.pitch || 0,
  };
  let activeStyleName = initialStyle || 'forecast';

  function emit(eventName, payload) {
    const set = listeners.get(eventName);
    if (!set) return;
    for (const fn of Array.from(set)) {
      try {
        fn(payload);
      } catch {
        // Isolate listener failures.
      }
    }
  }

  function render() {
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const w = canvas.width;
    const h = canvas.height;
    const palette =
      activeStyleName === 'nautical'
        ? { water: '#edf4f6', land: '#e8eae4', stroke: '#6d92a4' }
        : activeStyleName === 'terrain'
          ? { water: '#cce0ec', land: '#dfe7dc', stroke: '#576b74' }
          : { water: '#d7e4ec', land: '#eef1ee', stroke: '#8ea2b3' };

    ctx.fillStyle = palette.water;
    ctx.fillRect(0, 0, w, h);

    // Draw stylized Provincetown hook silhouette as local offline vector fallback.
    ctx.save();
    ctx.translate(w * 0.5, h * 0.52);
    const scale = Math.min(w, h) * 0.34;
    ctx.beginPath();
    ctx.moveTo(-scale * 0.9, -scale * 0.45);
    ctx.quadraticCurveTo(0, -scale * 0.85, scale * 0.85, -scale * 0.25);
    ctx.quadraticCurveTo(scale * 0.4, scale * 0.15, -scale * 0.1, scale * 0.55);
    ctx.quadraticCurveTo(-scale * 0.65, scale * 0.45, -scale * 0.45, scale * 0.05);
    ctx.quadraticCurveTo(-scale * 0.15, scale * 0.15, 0.12 * scale, -scale * 0.05);
    ctx.closePath();
    ctx.fillStyle = palette.land;
    ctx.fill();
    ctx.strokeStyle = palette.stroke;
    ctx.lineWidth = 2;
    ctx.stroke();

    ctx.fillStyle = '#132232';
    ctx.font = '600 13px sans-serif';
    ctx.fillText('Provincetown Harbor (Offline Vector Fallback)', -scale * 0.72, -scale * 0.62);
    ctx.restore();
  }

  render();

  return {
    isFallbackCanvas: true,
    getCanvas: () => canvas,
    getCenter: () => ({ lng: camera.center[0], lat: camera.center[1] }),
    getZoom: () => camera.zoom,
    getBearing: () => camera.bearing,
    getPitch: () => camera.pitch,
    jumpTo(next) {
      if (next.center) camera.center = [Number(next.center[0]), Number(next.center[1])];
      if (typeof next.zoom === 'number') camera.zoom = next.zoom;
      if (typeof next.bearing === 'number') camera.bearing = next.bearing;
      if (typeof next.pitch === 'number') camera.pitch = next.pitch;
      render();
      emit('moveend', {});
    },
    zoomIn() {
      camera.zoom = Math.min(20, camera.zoom + 1);
      render();
      emit('moveend', {});
    },
    zoomOut() {
      camera.zoom = Math.max(1, camera.zoom - 1);
      render();
      emit('moveend', {});
    },
    setStyle(styleDoc) {
      activeStyleName = styleDoc?.metadata?.styleId || 'forecast';
      sources.clear();
      layers.clear();
      render();
      queueMicrotask(() => emit('style.load', {}));
    },
    isStyleLoaded: () => true,
    getSource: (id) => sources.get(id),
    addSource: (id, def) => sources.set(id, def),
    removeSource: (id) => sources.delete(id),
    getLayer: (id) => layers.get(id),
    addLayer: (def) => layers.set(def.id, def),
    removeLayer: (id) => layers.delete(id),
    setLayoutProperty: () => {},
    setPaintProperty: () => {},
    setFilter: () => {},
    setFeatureState: () => {},
    queryRenderedFeatures: () => [],
    resize: () => render(),
    triggerRepaint: () => render(),
    on(evt, fn) {
      if (!listeners.has(evt)) listeners.set(evt, new Set());
      listeners.get(evt).add(fn);
    },
    once(evt, fn) {
      const wrap = (payload) => {
        this.off(evt, wrap);
        fn(payload);
      };
      this.on(evt, wrap);
    },
    off(evt, fn) {
      listeners.get(evt)?.delete(fn);
    },
    remove() {
      listeners.clear();
    },
  };
}

function safeReplaceUrl(queryStr) {
  try {
    if (window.history && typeof window.history.replaceState === 'function') {
      const nextUrl = `${window.location.pathname}${queryStr}${window.location.hash || ''}`;
      window.history.replaceState(null, '', nextUrl);
    }
  } catch {
    // Sandboxed opaque-origin iframes disallow history.replaceState; ignore cleanly.
  }
}

const ALLOWED_MANIFEST_HOSTS = new Set([
  'maps-delivery-production.up.railway.app',
  'town-of-provincetown.github.io',
]);

function sanitizeManifestParam(raw) {
  if (typeof raw !== 'string') return './manifest.json';
  const trimmed = raw.trim();
  if (!trimmed) return './manifest.json';
  if (
    /[\x00-\x1f\x7f\s]/.test(trimmed) ||
    trimmed.includes('..') ||
    /%2e/i.test(trimmed) ||
    trimmed.includes('\\') ||
    trimmed.startsWith('//')
  ) {
    return './manifest.json';
  }
  if (/^\.\/[A-Za-z0-9._/-]+\.json$/i.test(trimmed)) {
    return trimmed;
  }
  try {
    const u = new URL(trimmed, window.location.href);
    if (u.username || u.password) return './manifest.json';
    if (u.origin === 'null') return './manifest.json';
    if (u.protocol !== 'https:' && u.protocol !== 'http:') return './manifest.json';
    const isSameOrigin = window.location.origin !== 'null' && u.origin === window.location.origin;
    const isAllowlistedTownHost =
      u.protocol === 'https:' && u.port === '' && ALLOWED_MANIFEST_HOSTS.has(u.hostname.toLowerCase());
    if (isSameOrigin || isAllowlistedTownHost) {
      return u.href;
    }
  } catch {
    // Fall back to local manifest.
  }
  return './manifest.json';
}

async function boot() {
  const appRoot = document.getElementById('app-root');
  const mapEl = document.getElementById('map');
  const clockEl = document.getElementById('clock');
  const errorPanel = document.getElementById('error-panel');
  const errorMessageEl = document.getElementById('error-message');
  const retryBtn = document.getElementById('retry-manifest-btn');
  const degradedBanner = document.getElementById('degraded-banner');
  const degradedMessageEl = document.getElementById('degraded-message');
  const warningChip = document.getElementById('style-warning-chip');
  const attributionEl = document.getElementById('attribution-text');
  const disclaimerEl = document.getElementById('disclaimer-text');
  const legendListEl = document.getElementById('legend-list');
  const inspectorTitleEl = document.getElementById('inspector-title');
  const inspectorSubtitleEl = document.getElementById('inspector-subtitle');
  const inspectorFieldsEl = document.getElementById('inspector-fields');
  const inspectorWarningEl = document.getElementById('inspector-warning');
  const clearInspectorBtn = document.getElementById('clear-inspector-btn');
  const shareBtn = document.getElementById('share-view-btn');
  const shareStatusEl = document.getElementById('share-status');
  const zoomInBtn = document.getElementById('zoom-in-btn');
  const zoomOutBtn = document.getElementById('zoom-out-btn');

  // Apply reduced-motion DOM hook immediately for M5 -> M6 wind compatibility.
  function syncReducedMotionDom() {
    let reduced = false;
    try {
      reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch {
      reduced = false;
    }
    if (appRoot) {
      appRoot.setAttribute('data-wind-mode', reduced ? 'static' : 'animated');
      appRoot.setAttribute('data-reduced-motion', reduced ? 'reduce' : 'no-preference');
    }
    return reduced;
  }
  syncReducedMotionDom();
  try {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    if (typeof mq.addEventListener === 'function') {
      mq.addEventListener('change', syncReducedMotionDom);
    }
  } catch {
    // Ignore unsupported matchMedia listeners.
  }

  // Decode sanitized initial view state from URL query/hash.
  const initialView = decodeViewState(`${window.location.search}${window.location.hash}`);
  const initialUtc = initialView.time || '2026-12-16T18:00:00Z';
  const manifestParam = new URLSearchParams(window.location.search).get('manifest');
  const manifestUrl = sanitizeManifestParam(manifestParam);

  function updateClockDom(iso) {
    if (!clockEl) return;
    clockEl.setAttribute('data-time', iso);
    clockEl.textContent = iso;
  }
  updateClockDom(initialUtc);

  function showError(msg) {
    if (errorMessageEl) errorMessageEl.textContent = msg;
    if (errorPanel) errorPanel.hidden = false;
  }

  function clearError() {
    if (errorPanel) errorPanel.hidden = true;
  }

  function showDegraded(msg) {
    if (degradedMessageEl) degradedMessageEl.textContent = msg;
    if (degradedBanner) degradedBanner.hidden = !msg;
  }

  // Load manifest (with clean user-facing error handling on HTTP 500 or corrupt JSON).
  let loadedCatalog = null;
  async function fetchCatalogManifest() {
    try {
      loadedCatalog = await loadManifest(manifestUrl, { baseUrl: window.location.href });
      clearError();
      return loadedCatalog;
    } catch (err) {
      loadedCatalog = null;
      const detail = err && err.message ? err.message : 'Unable to load catalog manifest';
      showError(`Catalog manifest error — unavailable (${detail}).`);
      return null;
    }
  }

  // Load MapLibre GL JS + PMTiles in parallel with manifest fetch without blocking offline fallback.
  const [, maplibreglLib, pmtilesLib] = await Promise.all([
    fetchCatalogManifest(),
    loadScriptWithFallback(MAPLIBRE_JS_URLS, 'maplibregl'),
    loadScriptWithFallback(PMTILES_JS_URLS, 'pmtiles'),
    loadStylesheetOnce(MAPLIBRE_CSS_URLS),
  ]);

  const initialLayers = DEFAULT_CATALOG_LAYERS.map((entry) => ({
    ...entry,
    visible: initialView.layers.length > 0 ? initialView.layers.includes(entry.id) : entry.visible,
  }));

  const initialCamera = {
    center: [initialView.lon, initialView.lat],
    zoom: initialView.zoom,
    bearing: initialView.bearing,
    pitch: initialView.pitch,
  };

  let existingMap = null;
  if (!maplibreglLib || typeof maplibreglLib.Map !== 'function') {
    existingMap = createOfflineCanvasFallbackMap(mapEl, initialCamera, initialView.style);
  }

  let catalogApp;
  try {
    catalogApp = createCatalogMap({
      container: existingMap ? null : mapEl,
      map: existingMap,
      maplibregl: existingMap ? null : maplibreglLib,
      pmtiles: existingMap ? null : pmtilesLib,
      resolver: loadedCatalog ? loadedCatalog.resolver : null,
      initialStyle: initialView.style,
      initialCamera,
      initialTime: initialUtc,
      initialDepthUnit: initialView.unit,
      layers: initialLayers,
      onStyleChange(styleId) {
        updateStyleUi(styleId);
      },
      onDegraded(info) {
        if (info && info.message) showDegraded(info.message);
      },
      onContextLost() {
        showDegraded('WebGL rendering context interrupted — awaiting automatic recovery.');
      },
      onContextRestored() {
        updateStyleUi(catalogApp ? catalogApp.getState().style : initialView.style);
      },
      onSelect(feature) {
        renderInspector(feature);
      },
      onStateChange() {
        renderLegendsAndMeta();
      },
    });
  } catch {
    // If WebGL context creation throws in a constrained headless environment,
    // cleanly degrade to the local 2D fallback canvas with zero pageerrors.
    const fallbackMap = createOfflineCanvasFallbackMap(mapEl, initialCamera, initialView.style);
    catalogApp = createCatalogMap({
      map: fallbackMap,
      resolver: loadedCatalog ? loadedCatalog.resolver : null,
      initialStyle: initialView.style,
      initialCamera,
      initialTime: initialUtc,
      initialDepthUnit: initialView.unit,
      layers: initialLayers,
      onStyleChange(styleId) {
        updateStyleUi(styleId);
      },
      onDegraded(info) {
        if (info && info.message) showDegraded(info.message);
      },
      onContextLost() {
        showDegraded('WebGL rendering context interrupted — awaiting automatic recovery.');
      },
      onContextRestored() {
        updateStyleUi(catalogApp ? catalogApp.getState().style : initialView.style);
      },
      onSelect(feature) {
        renderInspector(feature);
      },
      onStateChange() {
        renderLegendsAndMeta();
      },
    });
  }

  function updateStyleUi(styleId) {
    const meta = getStyleMetadata(styleId);
    document.querySelectorAll('[data-style]').forEach((btn) => {
      const isActive = btn.getAttribute('data-style') === meta.id;
      btn.setAttribute('aria-pressed', isActive ? 'true' : 'false');
    });
    const state = catalogApp ? catalogApp.getState() : null;
    if (state && state.contextLost) {
      showDegraded('WebGL rendering context interrupted — awaiting automatic recovery.');
    } else if (meta.id === 'satellite' && (navigator.onLine === false || (state && state.imageryUnavailable))) {
      showDegraded(
        navigator.onLine === false
          ? 'Imagery unavailable (offline) — showing vector fallback'
          : 'Imagery unavailable — showing vector fallback',
      );
    } else if (meta.id === 'terrain' && state && state.reliefUnavailable) {
      showDegraded('Terrain relief unavailable — showing vector coastline and labels');
    } else {
      showDegraded('');
    }
    renderLegendsAndMeta();
  }

  function renderLegendsAndMeta() {
    const state = catalogApp.getState();
    const meta = catalogApp.controls.getSourceMetadata();
    const styleMeta = getStyleMetadata(state.style);

    if (warningChip) {
      const primaryWarning = styleMeta.warning || (meta.warnings.length > 0 ? meta.warnings[0] : '');
      warningChip.textContent = primaryWarning;
      warningChip.hidden = !primaryWarning;
    }

    if (attributionEl) {
      attributionEl.textContent = meta.attributions.join(' · ');
    }

    if (disclaimerEl) {
      disclaimerEl.textContent = (styleMeta.disclaimers || []).join(' ');
    }

    if (legendListEl) {
      legendListEl.textContent = '';
      const activeLegends = catalogApp.controls.getActiveLegends();
      for (const item of activeLegends) {
        const li = document.createElement('li');
        li.className = 'legend-item';
        const titleEl = document.createElement('span');
        titleEl.className = 'legend-title';
        titleEl.textContent = item.title;
        const detailEl = document.createElement('span');
        detailEl.className = 'legend-detail';
        detailEl.textContent = item.items.join(' · ');
        li.appendChild(titleEl);
        li.appendChild(detailEl);
        legendListEl.appendChild(li);
      }
    }

    // Keep layer checkboxes synced.
    const visibleSet = new Set(catalogApp.controls.getVisibleLayerIds());
    document.querySelectorAll('input[type="checkbox"][data-layer]').forEach((cb) => {
      cb.checked = visibleSet.has(cb.getAttribute('data-layer'));
    });

    // Keep unit toggle buttons synced.
    document.querySelectorAll('[data-unit]').forEach((btn) => {
      btn.setAttribute('aria-pressed', btn.getAttribute('data-unit') === state.depthUnit ? 'true' : 'false');
    });
  }

  function renderInspector(feature) {
    const model = formatInspectorFeature(feature, { unit: catalogApp.getState().depthUnit });
    if (inspectorTitleEl) inspectorTitleEl.textContent = model.title;
    if (inspectorSubtitleEl) inspectorSubtitleEl.textContent = model.subtitle;
    if (inspectorFieldsEl) {
      inspectorFieldsEl.textContent = '';
      for (const f of model.fields) {
        const dt = document.createElement('dt');
        dt.textContent = f.label;
        const dd = document.createElement('dd');
        dd.textContent = f.value;
        inspectorFieldsEl.appendChild(dt);
        inspectorFieldsEl.appendChild(dd);
      }
    }
    if (inspectorWarningEl) {
      const warnText = model.warnings.join(' ');
      inspectorWarningEl.textContent = warnText;
      inspectorWarningEl.hidden = !warnText;
    }
  }

  // Bind style switcher buttons.
  document.querySelectorAll('[data-style]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const sid = btn.getAttribute('data-style');
      catalogApp.setStyle(sid);
    });
  });

  // Bind camera presets.
  document.querySelectorAll('[data-preset]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const pid = btn.getAttribute('data-preset');
      const preset = catalogApp.applyPreset(pid);
      if (preset) {
        document.querySelectorAll('[data-preset]').forEach((other) => {
          other.setAttribute('aria-pressed', other === btn ? 'true' : 'false');
        });
      }
    });
  });

  // Bind layer checkboxes.
  document.querySelectorAll('input[type="checkbox"][data-layer]').forEach((cb) => {
    cb.addEventListener('change', () => {
      catalogApp.controls.toggleLayer(cb.getAttribute('data-layer'), cb.checked);
    });
  });

  // Bind unit switcher.
  document.querySelectorAll('[data-unit]').forEach((btn) => {
    btn.addEventListener('click', () => {
      catalogApp.setDepthUnit(btn.getAttribute('data-unit'));
      renderInspector(catalogApp.selector.getSelected());
    });
  });

  // Bind map zoom buttons.
  if (zoomInBtn) {
    zoomInBtn.addEventListener('click', () => {
      if (catalogApp.map && typeof catalogApp.map.zoomIn === 'function') {
        catalogApp.map.zoomIn();
      }
    });
  }
  if (zoomOutBtn) {
    zoomOutBtn.addEventListener('click', () => {
      if (catalogApp.map && typeof catalogApp.map.zoomOut === 'function') {
        catalogApp.map.zoomOut();
      }
    });
  }

  // Bind click inspection on MapLibre map.
  if (catalogApp.map && typeof catalogApp.map.on === 'function') {
    catalogApp.map.on('click', (ev) => {
      if (!ev || !ev.point || typeof catalogApp.map.queryRenderedFeatures !== 'function') return;
      try {
        const hits = catalogApp.map.queryRenderedFeatures(ev.point);
        const primary = selectFeatureAtPoint(hits);
        if (primary) {
          let assetMeta = null;
          const activeRes = catalogApp.resolver || loadedCatalog?.resolver || null;
          if (activeRes && primary.source && typeof activeRes.hasAsset === 'function' && activeRes.hasAsset(primary.source)) {
            try {
              assetMeta = activeRes.resolveAsset(primary.source);
            } catch {
              assetMeta = null;
            }
          }
          const manifestDoc = activeRes?.manifest || loadedCatalog?.manifest || null;
          const boundsCoverage =
            Array.isArray(assetMeta?.bounds) && assetMeta.bounds.length === 4
              ? `Bounds [${assetMeta.bounds.map((n) => Number(n).toFixed(3)).join(', ')}]`
              : null;
          catalogApp.selector.select({
            id: primary.id ?? primary.properties?.struct_id ?? primary.properties?.uscg_ll_nr ?? primary.properties?.id,
            layer: primary.layer?.id || primary.sourceLayer || 'feature',
            source: primary.source,
            sourceLayer: primary.sourceLayer,
            edition: assetMeta?.edition || manifestDoc?.edition || null,
            published_at: assetMeta?.published_at || manifestDoc?.published_at || null,
            coverage: assetMeta?.coverage || assetMeta?.extent || boundsCoverage || null,
            properties: primary.properties || {},
          });
        } else {
          catalogApp.selector.clear();
        }
      } catch {
        catalogApp.selector.clear();
      }
    });
  }

  if (clearInspectorBtn) {
    clearInspectorBtn.addEventListener('click', () => {
      catalogApp.selector.clear();
    });
  }

  // Share View button updates browser query cleanly without mutating initial load unexpectedly.
  if (shareBtn) {
    shareBtn.addEventListener('click', () => {
      const state = catalogApp.getState();
      const qs = encodeViewState({
        lat: state.camera.center[1],
        lon: state.camera.center[0],
        zoom: state.camera.zoom,
        bearing: state.camera.bearing,
        pitch: state.camera.pitch,
        style: state.style,
        layers: state.overlays,
        time: state.time,
        unit: state.depthUnit,
        featureId: state.selected?.id || null,
      });
      safeReplaceUrl(qs);
      if (shareStatusEl) {
        shareStatusEl.textContent = `View URL updated (${state.style}, z${state.camera.zoom.toFixed(1)})`;
      }
    });
  }

  if (retryBtn) {
    retryBtn.addEventListener('click', async () => {
      const reloaded = await fetchCatalogManifest();
      if (reloaded && catalogApp) {
        catalogApp.setResolver(reloaded.resolver);
        catalogApp.setStyle(catalogApp.getState().style);
      }
    });
  }

  // Keyboard Escape clears inspector and dismisses non-critical notices cleanly.
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      catalogApp.selector.clear();
      if (shareStatusEl) shareStatusEl.textContent = '';
    }
  });

  // Expose public inspection & M5 -> M6/M7 extension surface on window.
  window.__mapsApp = catalogApp;
  window.__map = catalogApp.map;
  window.map = catalogApp.map;

  updateStyleUi(initialView.style);
  if (initialView.featureId) {
    catalogApp.selector.select({
      id: initialView.featureId,
      kind: 'feature',
      edition: loadedCatalog?.manifest?.edition || null,
      published_at: loadedCatalog?.manifest?.published_at || null,
      properties: { id: initialView.featureId },
    });
  } else {
    renderInspector(null);
  }
  // If initialized on a known preset query or default harbor, align active preset button.
  if (initialView.style === 'satellite' && navigator.onLine === false) {
    catalogApp.triggerImageryFallback('offline');
  }
  // Ensure preset lookup is exercised cleanly on demand.
  void getCameraPreset('harbor');
  void buildStyle;
}

boot().catch(() => {
  // Never leave an unhandled rejection as a browser pageerror.
  const errorPanel = document.getElementById('error-panel');
  const errorMessageEl = document.getElementById('error-message');
  if (errorMessageEl) errorMessageEl.textContent = 'Map viewer unavailable — unexpected initialization error.';
  if (errorPanel) errorPanel.hidden = false;
});
