/**
 * High-level MapLibre lifecycle controller (`createCatalogMap`) combining
 * `coords.mjs`, `resolver.mjs`, `styles.mjs`, and `controls.mjs` with
 * serialized style switching, WebGL context-loss recovery, Satellite/Terrain
 * outage fallback, and reduced-motion extension hooks for downstream overlays.
 *
 * Strictly uses sibling `./` relative imports so `maps/client/` and
 * `browser/maps/` remain byte-identical across serve roots.
 */

export * from './coords.mjs';
export * from './resolver.mjs';
export * from './styles.mjs';
export * from './controls.mjs';
export * from './weather.mjs';
export * from './flood.mjs';

import {
  DEFAULT_VIEW_STATE,
  createLayerControlState,
  getCameraPreset,
  selectFeatureAtPoint,
} from './controls.mjs';
import {
  createFeatureSelector,
  createLayerManager,
  registerPmtilesProtocol,
} from './resolver.mjs';
import {
  DEFAULT_STYLE_ID,
  WEATHER_OVERLAY_ANCHOR_ID,
  applyDepthUnit,
  buildStyle,
  getStyleMetadata,
  isImageryProviderUrl,
  isReliefProviderUrl,
} from './styles.mjs';

const SATELLITE_RASTER_LAYER_IDS = [
  'imagery-gibs-bluemarble',
  'imagery-eox-s2cloudless',
  'imagery-massgis-2023',
];

function detectReducedMotion() {
  try {
    return Boolean(
      typeof window !== 'undefined' &&
        typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    );
  } catch {
    return false;
  }
}

function isOfflineNow() {
  try {
    return typeof navigator !== 'undefined' && navigator.onLine === false;
  } catch {
    return false;
  }
}

function readCamera(map, fallbackCamera) {
  if (map && typeof map.getCenter === 'function' && typeof map.getZoom === 'function') {
    const c = map.getCenter();
    if (c && Number.isFinite(c.lng) && Number.isFinite(c.lat)) {
      return {
        center: [Number(c.lng), Number(c.lat)],
        zoom: Number(map.getZoom()),
        bearing: typeof map.getBearing === 'function' ? Number(map.getBearing()) : 0,
        pitch: typeof map.getPitch === 'function' ? Number(map.getPitch()) : 0,
      };
    }
  }
  return {
    center: [...fallbackCamera.center],
    zoom: fallbackCamera.zoom,
    bearing: fallbackCamera.bearing,
    pitch: fallbackCamera.pitch,
  };
}

/**
 * Create a resilient, style-switchable MapLibre catalog map controller.
 *
 * Accepts either an existing MapLibre `map` instance or `{ container, maplibregl, pmtiles }`.
 * Serializes rapid `setStyle()` calls cleanly while preserving camera, overlays,
 * depth unit, selected feature, and UTC time cursor.
 */
export function createCatalogMap(options = {}) {
  const {
    container = null,
    maplibregl = null,
    pmtiles = null,
    map: existingMap = null,
    resolver = null,
    sources = null,
    initialStyle = DEFAULT_STYLE_ID,
    initialCamera = null,
    initialTime = null,
    initialDepthUnit = 'ft',
    layers = [],
    onStyleChange = null,
    onDegraded = null,
    onContextLost = null,
    onContextRestored = null,
    onSelect = null,
    onStateChange = null,
  } = options;

  if (maplibregl && pmtiles) {
    registerPmtilesProtocol(maplibregl, pmtiles);
  }

  let activeResolver = resolver;
  let currentStyleId = getStyleMetadata(initialStyle).id;
  let appliedStyleId = currentStyleId;
  const normalizedInitUnit = typeof initialDepthUnit === 'string' ? initialDepthUnit.trim().toLowerCase() : '';
  let depthUnit =
    normalizedInitUnit === 'm' || normalizedInitUnit === 'meter' || normalizedInitUnit === 'meters' ? 'm' : 'ft';
  let currentTime = initialTime || new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  let imageryUnavailable = currentStyleId === 'satellite' && isOfflineNow();
  let reliefUnavailable = false;
  let contextLost = false;
  let prefersReducedMotion = detectReducedMotion();

  let trackedCamera = {
    center: initialCamera?.center ? [...initialCamera.center] : [DEFAULT_VIEW_STATE.lon, DEFAULT_VIEW_STATE.lat],
    zoom: typeof initialCamera?.zoom === 'number' ? initialCamera.zoom : DEFAULT_VIEW_STATE.zoom,
    bearing: typeof initialCamera?.bearing === 'number' ? initialCamera.bearing : 0,
    pitch: typeof initialCamera?.pitch === 'number' ? initialCamera.pitch : 0,
  };

  function makeStyleDoc(styleId) {
    return buildStyle(styleId, {
      resolver: activeResolver,
      sources,
      depthUnit,
      imageryUnavailable,
      reliefUnavailable,
    });
  }

  const map =
    existingMap ||
    (maplibregl && container
      ? new maplibregl.Map({
          container,
          style: makeStyleDoc(currentStyleId),
          center: trackedCamera.center,
          zoom: trackedCamera.zoom,
          bearing: trackedCamera.bearing,
          pitch: trackedCamera.pitch,
          attributionControl: false,
          preserveDrawingBuffer: true,
          canvasContextAttributes: { preserveDrawingBuffer: true },
        })
      : null);

  const layerManager = createLayerManager(map);
  const selector = createFeatureSelector({ map, onChange: onSelect });
  const controls = createLayerControlState({
    layers,
    activeStyle: currentStyleId,
    onChange: () => {
      syncControlLayerVisibility();
      emitState();
    },
  });
  const extensions = new Map();

  function syncControlLayerVisibility() {
    if (!map || typeof map.setLayoutProperty !== 'function') return;
    for (const item of controls.getLayers()) {
      for (const layerId of item.layerIds || [item.id]) {
        try {
          if (typeof map.getLayer === 'function' && map.getLayer(layerId)) {
            map.setLayoutProperty(layerId, 'visibility', item.visible ? 'visible' : 'none');
          }
        } catch {
          // Ignore transient style load races; reapplied on style.load.
        }
      }
    }
  }

  function applySatelliteFallbackPaint() {
    if (!map || typeof map.setPaintProperty !== 'function') return;
    for (const id of SATELLITE_RASTER_LAYER_IDS) {
      try {
        if (typeof map.getLayer === 'function' && map.getLayer(id)) {
          map.setPaintProperty(id, 'raster-opacity', 0);
        }
      } catch {
        // Ignore transient style load states.
      }
    }
  }

  function applyTerrainFallbackPaint() {
    if (!map || typeof map.setPaintProperty !== 'function') return;
    try {
      if (typeof map.getLayer === 'function' && map.getLayer('terrain-topobathy-hillshade')) {
        map.setPaintProperty('terrain-topobathy-hillshade', 'raster-opacity', 0);
      }
      if (typeof map.getLayer === 'function' && map.getLayer('terrain-topobathy-dem-hillshade')) {
        map.setPaintProperty('terrain-topobathy-dem-hillshade', 'hillshade-exaggeration', 0);
      }
    } catch {
      // Ignore transient style load states.
    }
  }

  function triggerImageryFallback(reason = 'upstream_error') {
    const firstTrigger = !imageryUnavailable;
    imageryUnavailable = true;
    applySatelliteFallbackPaint();
    const message = isOfflineNow()
      ? 'Imagery unavailable (offline) — showing vector fallback'
      : 'Imagery unavailable — showing vector fallback';
    if (typeof onDegraded === 'function') {
      onDegraded({ kind: 'imagery', style: currentStyleId, reason, message, firstTrigger });
    }
    emitState();
  }

  function triggerTerrainFallback(reason = 'relief_error') {
    const firstTrigger = !reliefUnavailable;
    reliefUnavailable = true;
    applyTerrainFallbackPaint();
    const message = 'Terrain relief unavailable — showing vector coastline and labels';
    if (typeof onDegraded === 'function') {
      onDegraded({ kind: 'terrain', style: currentStyleId, reason, message, firstTrigger });
    }
    emitState();
  }

  // Serialized style-switch queue to prevent MapLibre "Style is not done loading"
  // or duplicate source/layer collisions under rapid sequential switches.
  let styleApplying = false;
  let pendingStyleId = null;
  let pendingResolvers = [];
  let resolverDirty = false;
  let transitionToken = 0;
  let fallbackTimer = null;

  function clearFallbackTimer() {
    if (fallbackTimer !== null) {
      clearTimeout(fallbackTimer);
      fallbackTimer = null;
    }
  }

  function resolvePending(styleId) {
    const toResolve = pendingResolvers;
    pendingResolvers = [];
    for (const fn of toResolve) {
      fn(styleId);
    }
  }

  function reapplyPostStyleLoad(savedCamera, completedStyleId) {
    if (map && typeof map.jumpTo === 'function') {
      try {
        map.jumpTo({
          center: savedCamera.center,
          zoom: savedCamera.zoom,
          bearing: savedCamera.bearing,
          pitch: savedCamera.pitch,
        });
      } catch {
        // Ignore if map was destroyed.
      }
    }
    try {
      layerManager.reapplyAll();
    } catch {
      // Ignore transient replay errors.
    }
    syncControlLayerVisibility();
    if (completedStyleId === 'nautical') {
      try {
        applyDepthUnit(map, depthUnit);
      } catch {
        // Ignore transient style state.
      }
    }
    if (completedStyleId === 'satellite' && (imageryUnavailable || isOfflineNow())) {
      triggerImageryFallback(isOfflineNow() ? 'offline' : 'cached_outage');
    }
    if (completedStyleId === 'terrain' && reliefUnavailable) {
      applyTerrainFallbackPaint();
    }
    for (const ext of extensions.values()) {
      if (ext && typeof ext.onStyleLoad === 'function') {
        try {
          ext.onStyleLoad(map, { styleId: completedStyleId, anchorId: WEATHER_OVERLAY_ANCHOR_ID });
        } catch {
          // Isolate extension hooks.
        }
      }
    }
  }

  function executeStyleTransition(targetId) {
    const normalized = getStyleMetadata(targetId).id;
    const savedCamera = readCamera(map, trackedCamera);
    trackedCamera = savedCamera;
    appliedStyleId = normalized;
    resolverDirty = false;
    currentStyleId = pendingStyleId || normalized;
    controls.setStyle(currentStyleId);

    if (normalized === 'satellite' && isOfflineNow()) {
      imageryUnavailable = true;
    } else if (normalized !== 'satellite') {
      imageryUnavailable = false;
    }
    if (normalized !== 'terrain') {
      reliefUnavailable = false;
    }

    if (typeof onStyleChange === 'function') {
      onStyleChange(currentStyleId, getStyleMetadata(currentStyleId));
    }
    emitState();

    if (!map || typeof map.setStyle !== 'function') {
      if (normalized === 'satellite' && isOfflineNow()) {
        triggerImageryFallback('offline');
      }
      styleApplying = false;
      pendingStyleId = null;
      resolvePending(normalized);
      return;
    }

    styleApplying = true;
    clearFallbackTimer();
    const token = ++transitionToken;
    let settled = false;

    const finishTransition = () => {
      if (settled || token !== transitionToken) return;
      settled = true;
      clearFallbackTimer();

      if (pendingStyleId && (pendingStyleId !== appliedStyleId || resolverDirty)) {
        const nextId = pendingStyleId;
        pendingStyleId = null;
        executeStyleTransition(nextId);
        return;
      }

      pendingStyleId = null;
      currentStyleId = appliedStyleId;
      reapplyPostStyleLoad(savedCamera, appliedStyleId);
      styleApplying = false;
      resolvePending(appliedStyleId);
    };

    try {
      if (typeof map.once === 'function') {
        map.once('style.load', finishTransition);
      }
      map.setStyle(makeStyleDoc(normalized), { diff: false });
      // Only allow fallback settlement if map lacks `once` or explicitly reports
      // isStyleLoaded() === true (test mocks that do not emit style.load).
      // NEVER fire finishTransition while map.isStyleLoaded() is false, and skip
      // scheduling a timer if style.load settled synchronously inside setStyle().
      if (!settled) {
        if (typeof map.once !== 'function') {
          finishTransition();
        } else {
          fallbackTimer = setTimeout(() => {
            fallbackTimer = null;
            if (
              !settled &&
              token === transitionToken &&
              typeof map.isStyleLoaded === 'function' &&
              map.isStyleLoaded()
            ) {
              finishTransition();
            }
          }, 450);
        }
      }
    } catch {
      settled = true;
      transitionToken += 1;
      clearFallbackTimer();
      if (typeof map.off === 'function') {
        try {
          map.off('style.load', finishTransition);
        } catch {
          // Ignore listener removal errors on partial map mocks.
        }
      }
      styleApplying = false;
      const nextId =
        pendingStyleId && (pendingStyleId !== appliedStyleId || resolverDirty) ? pendingStyleId : null;
      pendingStyleId = null;
      if (nextId) {
        executeStyleTransition(nextId);
      } else {
        resolvePending(appliedStyleId);
      }
    }
  }

  function setStyle(styleId) {
    const normalized = getStyleMetadata(styleId).id;
    currentStyleId = normalized;
    controls.setStyle(normalized);

    return new Promise((resolve) => {
      pendingResolvers.push(resolve);
      if (styleApplying) {
        pendingStyleId = normalized;
        if (typeof onStyleChange === 'function') {
          onStyleChange(normalized, getStyleMetadata(normalized));
        }
        emitState();
        return;
      }
      executeStyleTransition(normalized);
    });
  }

  function setCamera(camera) {
    if (!camera || typeof camera !== 'object') return trackedCamera;
    const next = {
      center: Array.isArray(camera.center)
        ? [Number(camera.center[0]), Number(camera.center[1])]
        : typeof camera.lon === 'number' && typeof camera.lat === 'number'
          ? [camera.lon, camera.lat]
          : trackedCamera.center,
      zoom: typeof camera.zoom === 'number' ? camera.zoom : trackedCamera.zoom,
      bearing: typeof camera.bearing === 'number' ? camera.bearing : trackedCamera.bearing,
      pitch: typeof camera.pitch === 'number' ? camera.pitch : trackedCamera.pitch,
    };
    trackedCamera = next;
    if (map && typeof map.jumpTo === 'function') {
      try {
        map.jumpTo(next);
      } catch {
        // Ignore transient map state.
      }
    }
    emitState();
    return next;
  }

  function applyPreset(presetId) {
    const preset = getCameraPreset(presetId);
    if (!preset) return null;
    setCamera({
      center: preset.center,
      zoom: preset.zoom,
      bearing: preset.bearing,
      pitch: preset.pitch,
    });
    return preset;
  }

  function setDepthUnit(unit) {
    depthUnit = applyDepthUnit(map, unit);
    emitState();
    return depthUnit;
  }

  function setTime(isoUtc) {
    if (typeof isoUtc === 'string' && isoUtc.trim()) {
      currentTime = isoUtc.trim();
      emitState();
    }
    return currentTime;
  }

  function getWindRenderMode() {
    prefersReducedMotion = detectReducedMotion();
    if (prefersReducedMotion) {
      return {
        mode: 'static_barbs',
        animating: false,
        playing: false,
        paused: true,
        static: true,
        reducedMotion: true,
      };
    }
    return {
      mode: 'animated_particles',
      animating: true,
      playing: true,
      paused: false,
      static: false,
      reducedMotion: false,
    };
  }

  function getState() {
    const cam = readCamera(map, trackedCamera);
    trackedCamera = cam;
    const mountedOverlays = layerManager.getVisibleIds();
    const controlOverlays = controls.getVisibleLayerIds();
    const overlays = Array.from(new Set([...controlOverlays, ...mountedOverlays])).sort();
    return {
      style: currentStyleId,
      camera: cam,
      overlays,
      time: currentTime,
      depthUnit,
      selected: selector.getSelected(),
      imageryUnavailable,
      reliefUnavailable,
      contextLost,
      prefersReducedMotion: detectReducedMotion(),
      windRenderMode: getWindRenderMode(),
    };
  }

  function emitState() {
    if (typeof onStateChange === 'function') {
      onStateChange(getState());
    }
  }

  function registerOverlayExtension(name, extension) {
    if (typeof name === 'string' && name.trim()) {
      extensions.set(name.trim(), extension);
    }
    return extension;
  }

  function setResolver(nextResolver) {
    activeResolver = nextResolver || null;
    resolverDirty = true;
    emitState();
    return activeResolver;
  }

  // Wire MapLibre runtime event handlers (style load, errors, moveend, WebGL context loss).
  if (map && typeof map.on === 'function') {
    map.on('load', () => {
      try {
        layerManager.reapplyAll();
      } catch {
        // Ignore transient replay errors.
      }
      syncControlLayerVisibility();
      if (currentStyleId === 'nautical') applyDepthUnit(map, depthUnit);
      if (currentStyleId === 'satellite' && isOfflineNow()) {
        triggerImageryFallback('offline');
      }
      emitState();
    });

    map.on('moveend', () => {
      trackedCamera = readCamera(map, trackedCamera);
      emitState();
    });

    map.on('error', (ev) => {
      const errUrl =
        ev?.error?.url ||
        ev?.source?.url ||
        (Array.isArray(ev?.source?.tiles) ? ev.source.tiles[0] : '') ||
        '';
      const errMsg = String(ev?.error?.message || '');
      const status = ev?.error?.status ?? null;
      const sourceId = String(ev?.sourceId || '');

      const isImageryErr =
        sourceId.startsWith('imagery.') ||
        isImageryProviderUrl(errUrl) ||
        /(?:tiles\.arcgis\.com|tiles\.maps\.eox\.at|gibs\.earthdata\.nasa\.gov)/i.test(errMsg);

      // MassGIS offshore 404 reveals EOX/GIBS smoothly; 503/5xx/offline triggers vector fallback.
      if (isImageryErr && currentStyleId === 'satellite') {
        const isMassGisOffshore404 =
          status === 404 && (sourceId === 'imagery.aerial-massgis-2023' || /tiles\.arcgis\.com/i.test(errUrl));
        if (!isMassGisOffshore404) {
          triggerImageryFallback(status ? `http_${status}` : 'network_error');
        }
        return;
      }

      const isTerrainErr =
        sourceId.startsWith('terrain.') || isReliefProviderUrl(errUrl) || isReliefProviderUrl(errMsg);
      if (isTerrainErr && currentStyleId === 'terrain') {
        triggerTerrainFallback(status ? `http_${status}` : 'network_error');
      }
    });
  }

  // Attach WebGL context loss / restoration handlers cleanly on the map canvas.
  if (map && typeof map.getCanvas === 'function') {
    try {
      const canvas = map.getCanvas();
      if (canvas && typeof canvas.addEventListener === 'function') {
        canvas.addEventListener(
          'webglcontextlost',
          (ev) => {
            if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
            contextLost = true;
            if (typeof onContextLost === 'function') onContextLost(ev);
            emitState();
          },
          false,
        );
        canvas.addEventListener(
          'webglcontextrestored',
          (ev) => {
            contextLost = false;
            try {
              if (typeof map.resize === 'function') map.resize();
              if (typeof map.triggerRepaint === 'function') map.triggerRepaint();
            } catch {
              // Ignore recovery repaint errors on headless contexts.
            }
            if (typeof onContextRestored === 'function') onContextRestored(ev);
            emitState();
          },
          false,
        );
      }
    } catch {
      // Ignore environments without a DOM canvas.
    }
  }

  // Listen for browser offline/online transitions cleanly.
  const handleOffline = () => {
    if (currentStyleId === 'satellite') {
      triggerImageryFallback('offline');
    }
  };
  const handleOnline = () => {
    if (imageryUnavailable && currentStyleId === 'satellite') {
      imageryUnavailable = false;
      setStyle('satellite');
    }
  };
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('offline', handleOffline);
    window.addEventListener('online', handleOnline);
  }

  const controller = {
    map,
    get resolver() {
      return activeResolver;
    },
    setResolver,
    layerManager,
    selector,
    controls,
    get prefersReducedMotion() {
      return detectReducedMotion();
    },
    getWindRenderMode,
    getState,
    setStyle,
    setCamera,
    applyPreset,
    setDepthUnit,
    setTime,
    selectFeatureAtPoint,
    triggerImageryFallback,
    triggerTerrainFallback,
    registerOverlayExtension,
    destroy() {
      transitionToken += 1;
      clearFallbackTimer();
      styleApplying = false;
      pendingStyleId = null;
      resolvePending(currentStyleId);
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('offline', handleOffline);
        window.removeEventListener('online', handleOnline);
      }
      if (map && typeof map.remove === 'function') {
        try {
          map.remove();
        } catch {
          // Ignore teardown errors.
        }
      }
    },
  };

  return controller;
}
