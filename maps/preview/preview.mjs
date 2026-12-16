/**
 * Signed-out Tideline-style MapLibre GL JS preview for the V5.1 nautical chart.
 *
 * Loads the pinned V5.1 manifest (or a ?manifest=<url> override supporting both
 * immutable release manifests and current.json pointers), serves all 4 PMTiles
 * v3 archives via HTTP 206 Byte-Range requests with credentials omitted, and
 * converts raw-meter NOAA MLLW depths between feet and meters strictly client-side.
 */

export const M_TO_FT = 3.28084;

export const GLYPHS_URL =
  "https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf";

export const DEFAULT_MANIFEST_URL = "./manifest.json";

export const DEFAULT_VIEW = Object.freeze({
  lon: -70.1846,
  lat: 42.0509,
  zoom: 12,
});

export const REQUIRED_ASSET_IDS = Object.freeze({
  global: "basemap.global",
  protomaps: "basemap.protomaps-new-england",
  shoals: "basemap.nautical-shoals",
  noaa: "basemap.nautical-enc-detail",
});

export const TIDELINE_COLORS = Object.freeze({
  abyss: "#0D1B1E",
  slate: "#3F5157",
  muted: "#5F7075",
  paper: "#FBFCFB",
  fog: "#EDF0EF",
  line: "#D9E0E0",
  shoal: "#D2E4EB",
  band1: "#DFECF1",
  band2: "#ECF4F6",
  deep: "#F6F9F9",
  globalOcean: "#EEF5F7",
  land: "#E8EAE4",
  shoreline: "#86A0A7",
  dredgedFill: "#E7F0F3",
  sandWaveLine: "#7E959C",
  waterLabel: "#55717A",
  roadLine: "#CFD6D3",
  boundaryLine: "#B4C2C6",
});

const DEPTH_BAND_LABELS = Object.freeze({
  ft: ["0–7 ft", "7–16 ft", "16–33 ft", ">33 ft"],
  m: ["0–2 m", "2–5 m", "5–10 m", ">10 m"],
});

const MAX_LAT = 85;
const MAX_GRATICULE_LINES_PER_AXIS = 90;
const COARSE_STEPS_MIN = [60, 300, 600, 900, 1800];

let pmtilesProtocolRegistered = false;
let activeMap = null;
let currentUnit = "ft";
let degradedSources = new Set();

function clampNumber(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function parseFinite(raw) {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === "string" && raw.trim() === "") return null;
  const num = Number(raw);
  return Number.isFinite(num) ? num : null;
}

/**
 * Parse initial view coordinates from ?lat=&lon=&z= (or ?lng=&zoom=) and/or
 * #<z>/<lat>/<lon>. Unknown query params (e.g. ?style=...) are ignored cleanly.
 */
export function parseViewFromLocation(loc = window.location) {
  let view = { ...DEFAULT_VIEW };
  let unit = "ft";

  const rawHash = (loc.hash || "").replace(/^#/, "").trim();
  if (rawHash) {
    const parts = rawHash.split("/");
    if (parts.length >= 3) {
      const hz = parseFinite(parts[0]);
      const hlat = parseFinite(parts[1]);
      const hlon = parseFinite(parts[2]);
      if (hz !== null && hlat !== null && hlon !== null) {
        view = {
          zoom: clampNumber(hz, 0, 18),
          lat: clampNumber(hlat, -MAX_LAT, MAX_LAT),
          lon: clampNumber(hlon, -180, 180),
        };
      }
    }
  }

  const params = new URLSearchParams(loc.search || "");
  const qlat = parseFinite(params.get("lat"));
  const qlon = parseFinite(params.get("lon")) ?? parseFinite(params.get("lng"));
  const qz = parseFinite(params.get("z")) ?? parseFinite(params.get("zoom"));

  if (qlat !== null) view.lat = clampNumber(qlat, -MAX_LAT, MAX_LAT);
  if (qlon !== null) view.lon = clampNumber(qlon, -180, 180);
  if (qz !== null) view.zoom = clampNumber(qz, 0, 18);

  const qunit = (params.get("unit") || "").trim().toLowerCase();
  if (qunit === "ft" || qunit === "m") {
    unit = qunit;
  }

  return {
    view,
    unit,
    manifestParam: params.get("manifest"),
  };
}

function baseStepMinutes(zoom) {
  if (zoom >= 12) return 5;
  if (zoom >= 9) return 15;
  return 60;
}

function fitStepMinutes(spanDeg, initialStepMin) {
  const spanMin = spanDeg * 60;
  if (spanMin / initialStepMin <= MAX_GRATICULE_LINES_PER_AXIS) {
    return initialStepMin;
  }
  for (const stepMin of COARSE_STEPS_MIN) {
    if (stepMin > initialStepMin && spanMin / stepMin <= MAX_GRATICULE_LINES_PER_AXIS) {
      return stepMin;
    }
  }
  return COARSE_STEPS_MIN[COARSE_STEPS_MIN.length - 1];
}

function formatCoordinateLabel(totalMinutes, posHemi, negHemi, wrapLongitude = false) {
  let rounded = Math.round(totalMinutes);
  if (wrapLongitude) {
    rounded = ((((rounded + 10800) % 21600) + 21600) % 21600) - 10800;
    if (rounded === -10800) rounded = 10800;
    if (Math.abs(rounded) === 10800) return "180°";
  }
  if (rounded === 0) return "0°";
  const hemi = rounded > 0 ? posHemi : negHemi;
  const absMin = Math.abs(rounded);
  const degrees = Math.floor(absMin / 60);
  const minutes = absMin % 60;
  if (minutes === 0) {
    return `${degrees}°${hemi}`;
  }
  return `${degrees}°${String(minutes).padStart(2, "0")}′${hemi}`;
}

/**
 * Build dynamic GeoJSON meridian/parallel lines and edge labels for the viewport.
 */
export function buildGraticule(bounds, zoom = 10) {
  const raw = bounds || { west: -74.5, south: 40.5, east: -66.5, north: 47.6 };
  if (
    !Number.isFinite(raw.west) ||
    !Number.isFinite(raw.south) ||
    !Number.isFinite(raw.east) ||
    !Number.isFinite(raw.north)
  ) {
    return { type: "FeatureCollection", features: [] };
  }
  let west = raw.west;
  let east = raw.east;
  if (east - west > 360) {
    west = -180;
    east = 180;
  }
  const south = clampNumber(raw.south, -MAX_LAT, MAX_LAT);
  const north = clampNumber(raw.north, -MAX_LAT, MAX_LAT);
  if (west >= east || south >= north) {
    return { type: "FeatureCollection", features: [] };
  }

  const effectiveZoom = Number.isFinite(zoom) ? zoom : 10;
  const initialStep = baseStepMinutes(effectiveZoom);
  const stepMin = Math.max(
    fitStepMinutes(east - west, initialStep),
    fitStepMinutes(north - south, initialStep),
  );

  const features = [];
  const labelLat = south + (north - south) * 0.06;
  const labelLon = east - (east - west) * 0.06;

  const firstLonIdx = Math.ceil((west * 60) / stepMin);
  const lastLonIdx = Math.floor((east * 60) / stepMin);
  for (let idx = firstLonIdx; idx <= lastLonIdx; idx += 1) {
    const minutes = idx * stepMin;
    const lon = minutes / 60;
    features.push({
      type: "Feature",
      geometry: {
        type: "LineString",
        coordinates: [
          [lon, south],
          [lon, north],
        ],
      },
      properties: { kind: "line", axis: "meridian" },
    });
    features.push({
      type: "Feature",
      geometry: {
        type: "Point",
        coordinates: [lon, labelLat],
      },
      properties: {
        kind: "label",
        axis: "meridian",
        label: formatCoordinateLabel(minutes, "E", "W", true),
      },
    });
  }

  const firstLatIdx = Math.ceil((south * 60) / stepMin);
  const lastLatIdx = Math.floor((north * 60) / stepMin);
  for (let idx = firstLatIdx; idx <= lastLatIdx; idx += 1) {
    const minutes = idx * stepMin;
    const lat = minutes / 60;
    features.push({
      type: "Feature",
      geometry: {
        type: "LineString",
        coordinates: [
          [west, lat],
          [east, lat],
        ],
      },
      properties: { kind: "line", axis: "parallel" },
    });
    features.push({
      type: "Feature",
      geometry: {
        type: "Point",
        coordinates: [labelLon, lat],
      },
      properties: {
        kind: "label",
        axis: "parallel",
        label: formatCoordinateLabel(minutes, "N", "S"),
      },
    });
  }

  return { type: "FeatureCollection", features };
}

/**
 * Client-side MapLibre numeric formatting expression for NOAA MLLW meter fields.
 * Converts raw meters to rounded feet (* 3.28084) or tenths of a meter without
 * ever refetching vector tiles.
 */
export function depthValueExpression(prop, unit) {
  const raw = ["to-number", ["get", prop]];
  if (unit === "ft") {
    return ["to-string", ["round", ["*", raw, M_TO_FT]]];
  }
  return ["to-string", ["/", ["round", ["*", raw, 10]], 10]];
}

export function noaaSoundingTextField(unit) {
  const raw = ["to-number", ["get", "VALSOU"]];
  const mag =
    unit === "ft"
      ? ["to-string", ["round", ["*", ["abs", raw], M_TO_FT]]]
      : ["to-string", ["/", ["round", ["*", ["abs", raw], 10]], 10]];
  return [
    "case",
    ["<", raw, 0],
    ["concat", "(", mag, ")"],
    depthValueExpression("VALSOU", unit),
  ];
}

export function noaaContourTextField(unit) {
  return ["concat", depthValueExpression("VALDCO", unit), ` ${unit}`];
}

export function noaaDredgedTextField(unit) {
  const maintained = ["concat", depthValueExpression("DRVAL1", unit), ` ${unit}`];
  return [
    "case",
    ["all", ["has", "OBJNAM"], ["has", "DRVAL1"]],
    ["concat", ["get", "OBJNAM"], " · ", maintained],
    ["has", "DRVAL1"],
    maintained,
    ["has", "OBJNAM"],
    ["get", "OBJNAM"],
    "",
  ];
}

export function noaaSeabedTextField() {
  const padded = ["concat", ",", ["to-string", ["coalesce", ["get", "NATSUR"], ""]], ","];
  return [
    "case",
    [
      "any",
      ["in", ",9,", padded],
      ["in", ",18,", padded],
      ["in", ",5,", padded],
      ["in", ",6,", padded],
      ["in", ",7,", padded],
      ["in", ",8,", padded],
    ],
    "R",
    ["in", ",4,", padded],
    "S",
    [
      "any",
      ["in", ",1,", padded],
      ["in", ",2,", padded],
      ["in", ",3,", padded],
    ],
    "M",
    "",
  ];
}

function assertHttpUrl(urlObj, label) {
  if (urlObj.protocol !== "http:" && urlObj.protocol !== "https:") {
    throw new Error(`${label} must use http or https protocol (got ${urlObj.protocol})`);
  }
}

function hasUnsafePointerSegment(rawValue) {
  if (
    /[\x00-\x1f\x7f]/.test(rawValue) ||
    rawValue.includes("\\") ||
    /%2e/i.test(rawValue) ||
    /%5c/i.test(rawValue)
  ) {
    return true;
  }
  const pathOnly = rawValue.split(/[?#]/, 1)[0];
  return pathOnly.split("/").some((segment) => segment === ".." || segment.includes(".."));
}

function resolvePointerManifestPath(rawValue, activeUrl) {
  const rawPath = rawValue.trim();
  if (!rawPath) {
    throw new Error("Manifest pointer manifest_path must not be empty.");
  }
  if (!rawPath.startsWith("/") || rawPath.startsWith("//")) {
    throw new Error(
      `Manifest pointer manifest_path must be a root-relative path starting with "/": ${rawPath}`,
    );
  }
  if (hasUnsafePointerSegment(rawPath)) {
    throw new Error(`Manifest pointer manifest_path contains unsafe traversal sequence: ${rawPath}`);
  }
  const nextUrl = new URL(rawPath, activeUrl.origin);
  if (nextUrl.origin !== activeUrl.origin) {
    throw new Error(
      `Manifest pointer manifest_path must stay on origin ${activeUrl.origin} (got ${nextUrl.origin})`,
    );
  }
  return nextUrl;
}

function resolvePointerManifestKey(rawValue, activeUrl) {
  const rawKey = rawValue.trim();
  if (!rawKey) {
    throw new Error("Manifest pointer manifest_key must not be empty.");
  }
  if (rawKey.includes("://") || hasUnsafePointerSegment(rawKey)) {
    throw new Error(`Manifest pointer manifest_key contains unsafe traversal or scheme: ${rawKey}`);
  }
  const cleaned = rawKey.replace(/^\/+/, "");
  if (!cleaned) {
    throw new Error("Manifest pointer manifest_key must not be empty.");
  }
  const nextUrl = new URL(`/v1/maps/${cleaned}`, activeUrl.origin);
  if (nextUrl.origin !== activeUrl.origin || !nextUrl.pathname.startsWith("/v1/maps/")) {
    throw new Error(
      `Manifest pointer manifest_key must stay under ${activeUrl.origin}/v1/maps/ (got ${nextUrl.href})`,
    );
  }
  return nextUrl;
}

async function fetchJsonOmitCredentials(urlHref) {
  let response;
  try {
    response = await fetch(urlHref, {
      method: "GET",
      credentials: "omit",
      headers: { Accept: "application/json" },
    });
  } catch (err) {
    throw new Error(
      `Network or CORS error fetching ${urlHref}: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
  if (!response.ok) {
    throw new Error(`HTTP ${response.status} ${response.statusText || "error"} fetching ${urlHref}`);
  }
  try {
    return await response.json();
  } catch (err) {
    throw new Error(
      `Invalid JSON in manifest ${urlHref}: ${err instanceof Error ? err.message : String(err)}`,
    );
  }
}

/**
 * Load a V5.1 manifest or pointer document (current.json) with credentials omitted,
 * selecting the 4 V5.1 basemap assets by stable ID while ignoring any extra assets.
 */
export async function resolveBasemapManifest(rawUrl, baseHref = window.location.href) {
  const initialUrl = new URL(rawUrl || DEFAULT_MANIFEST_URL, baseHref);
  assertHttpUrl(initialUrl, "Manifest URL");

  let activeUrl = initialUrl;
  let doc = await fetchJsonOmitCredentials(activeUrl.href);

  // Follow pointer documents (e.g. /v1/maps/manifests/current.json) up to 2 hops.
  for (let hop = 0; hop < 2; hop += 1) {
    if (doc && Array.isArray(doc.assets) && doc.assets.length > 0) {
      break;
    }
    if (!doc || typeof doc !== "object") {
      throw new Error("Manifest response is not a JSON object.");
    }
    let nextUrl = null;
    if (typeof doc.manifest_url === "string" && doc.manifest_url.trim()) {
      nextUrl = new URL(doc.manifest_url.trim(), activeUrl.href);
    } else if (typeof doc.manifest_path === "string") {
      nextUrl = resolvePointerManifestPath(doc.manifest_path, activeUrl);
    } else if (typeof doc.manifest_key === "string") {
      nextUrl = resolvePointerManifestKey(doc.manifest_key, activeUrl);
    } else {
      break;
    }
    assertHttpUrl(nextUrl, "Resolved manifest URL");
    activeUrl = nextUrl;
    doc = await fetchJsonOmitCredentials(activeUrl.href);
  }

  if (!doc || !Array.isArray(doc.assets) || doc.assets.length === 0) {
    throw new Error(`Manifest at ${activeUrl.href} contains no assets.`);
  }

  const byId = new Map();
  for (const asset of doc.assets) {
    if (asset && typeof asset.id === "string") {
      byId.set(asset.id, asset);
    }
  }

  const selected = {};
  const missing = [];
  for (const [key, assetId] of Object.entries(REQUIRED_ASSET_IDS)) {
    const asset = byId.get(assetId);
    if (!asset || typeof asset.url !== "string" || !asset.url.trim()) {
      missing.push(assetId);
      continue;
    }
    const resolvedAssetUrl = new URL(asset.url.trim(), activeUrl.href);
    assertHttpUrl(resolvedAssetUrl, `Asset ${assetId} URL`);
    selected[key] = {
      ...asset,
      resolvedUrl: resolvedAssetUrl.href,
    };
  }

  if (missing.length > 0) {
    throw new Error(
      `Manifest at ${activeUrl.href} is missing required V5.1 basemap asset(s): ${missing.join(", ")}`,
    );
  }

  return {
    manifest: doc,
    manifestUrl: activeUrl.href,
    assets: selected,
  };
}

function buildVectorSource(asset) {
  const source = {
    type: "vector",
    tiles: [`pmtiles://${asset.resolvedUrl}/{z}/{x}/{y}`],
    minzoom: Number.isInteger(asset.minzoom) ? asset.minzoom : 0,
    maxzoom: Number.isInteger(asset.maxzoom) ? asset.maxzoom : 14,
  };
  if (Array.isArray(asset.bounds) && asset.bounds.length === 4) {
    source.bounds = asset.bounds.map(Number);
  }
  if (asset.rights && typeof asset.rights.attribution === "string") {
    source.attribution = asset.rights.attribution;
  }
  return source;
}

/**
 * Construct the complete Tideline-style MapLibre GL v8 specification for all 4
 * V5.1 PMTiles archives with explicit regional bounds and smooth z0-z17 overzoom.
 */
export function buildTidelineStyle(assets, depthUnit = "ft") {
  return {
    version: 8,
    glyphs: GLYPHS_URL,
    sources: {
      global: buildVectorSource(assets.global),
      protomaps: buildVectorSource(assets.protomaps),
      shoals: buildVectorSource(assets.shoals),
      noaa: buildVectorSource(assets.noaa),
      graticule: {
        type: "geojson",
        data: buildGraticule(),
      },
    },
    layers: [
      {
        id: "chart-background",
        type: "background",
        paint: {
          "background-color": TIDELINE_COLORS.deep,
        },
      },
      // 1. Global low-zoom underlay (z0-z5, overzoomed outside New England)
      {
        id: "global-ocean",
        type: "fill",
        source: "global",
        "source-layer": "ocean",
        filter: ["==", ["get", "kind"], "ocean"],
        paint: {
          "fill-color": TIDELINE_COLORS.globalOcean,
        },
      },
      {
        id: "global-land",
        type: "fill",
        source: "global",
        "source-layer": "land",
        paint: {
          "fill-color": TIDELINE_COLORS.land,
        },
      },
      {
        id: "global-coastline",
        type: "line",
        source: "global",
        "source-layer": "land",
        paint: {
          "line-color": TIDELINE_COLORS.shoreline,
          "line-width": 0.9,
        },
      },
      {
        id: "global-lakes",
        type: "fill",
        source: "global",
        "source-layer": "ocean",
        filter: ["==", ["get", "kind"], "lake"],
        paint: {
          "fill-color": TIDELINE_COLORS.shoal,
        },
      },
      {
        id: "global-boundaries",
        type: "line",
        source: "global",
        "source-layer": "boundaries",
        maxzoom: 7,
        paint: {
          "line-color": TIDELINE_COLORS.boundaryLine,
          "line-width": 0.85,
          "line-dasharray": [4, 2],
        },
      },
      // 2. Regional Protomaps New England ocean underlay (masks coarse global land inside NE)
      {
        id: "chart-ne-ocean-mask",
        type: "fill",
        source: "protomaps",
        "source-layer": "water",
        minzoom: 5,
        paint: {
          "fill-color": TIDELINE_COLORS.deep,
        },
      },
      // 3. NOAA Shoals overview (z0-z9; strict handoff to detailed ENC at z=10)
      {
        id: "chart-shoals",
        type: "fill",
        source: "shoals",
        "source-layer": "shoals",
        maxzoom: 10,
        paint: {
          "fill-color": TIDELINE_COLORS.shoal,
        },
      },
      // 4. NOAA Detailed ENC bathymetry & seabed geometry (z10-z14 + uncapped overzoom)
      {
        id: "chart-noaa-depare",
        type: "fill",
        source: "noaa",
        "source-layer": "depare",
        minzoom: 10,
        paint: {
          "fill-color": [
            "step",
            ["to-number", ["coalesce", ["get", "DRVAL2"], 999], 999],
            TIDELINE_COLORS.shoal,
            2.001,
            TIDELINE_COLORS.band1,
            5.001,
            TIDELINE_COLORS.band2,
            10.001,
            TIDELINE_COLORS.deep,
          ],
        },
      },
      {
        id: "chart-noaa-drgare-fill",
        type: "fill",
        source: "noaa",
        "source-layer": "drgare",
        minzoom: 10,
        paint: {
          "fill-color": TIDELINE_COLORS.dredgedFill,
          "fill-opacity": 0.5,
        },
      },
      {
        id: "chart-noaa-drgare-line",
        type: "line",
        source: "noaa",
        "source-layer": "drgare",
        minzoom: 11,
        paint: {
          "line-color": TIDELINE_COLORS.muted,
          "line-width": 1,
          "line-dasharray": [4, 3],
          "line-opacity": 0.65,
        },
      },
      {
        id: "chart-noaa-sndwav-fill",
        type: "fill",
        source: "noaa",
        "source-layer": "sndwav",
        minzoom: 11,
        filter: ["==", ["geometry-type"], "Polygon"],
        paint: {
          "fill-color": "#C9DDE3",
          "fill-opacity": 0.35,
        },
      },
      {
        id: "chart-noaa-sndwav-line",
        type: "line",
        source: "noaa",
        "source-layer": "sndwav",
        minzoom: 11,
        paint: {
          "line-color": TIDELINE_COLORS.sandWaveLine,
          "line-width": 1,
          "line-dasharray": [2, 2],
          "line-opacity": 0.6,
        },
      },
      {
        id: "chart-noaa-sndwav-point",
        type: "circle",
        source: "noaa",
        "source-layer": "sndwav",
        minzoom: 12,
        filter: ["==", ["geometry-type"], "Point"],
        paint: {
          "circle-radius": 2.5,
          "circle-color": TIDELINE_COLORS.sandWaveLine,
          "circle-opacity": 0.75,
        },
      },
      {
        id: "chart-noaa-depcnt-line",
        type: "line",
        source: "noaa",
        "source-layer": "depcnt",
        minzoom: 11,
        paint: {
          "line-color": TIDELINE_COLORS.muted,
          "line-width": 0.85,
          "line-opacity": 0.5,
        },
      },
      // 5. Protomaps New England land drawn ABOVE bathymetry for crisp coastal edges
      {
        id: "chart-land",
        type: "fill",
        source: "protomaps",
        "source-layer": "earth",
        minzoom: 5,
        paint: {
          "fill-color": TIDELINE_COLORS.land,
        },
      },
      {
        id: "chart-shoreline",
        type: "line",
        source: "protomaps",
        "source-layer": "earth",
        minzoom: 5,
        paint: {
          "line-color": TIDELINE_COLORS.shoreline,
          "line-width": 1,
        },
      },
      {
        id: "chart-water-inland",
        type: "fill",
        source: "protomaps",
        "source-layer": "water",
        minzoom: 6,
        filter: ["!=", ["get", "kind"], "ocean"],
        paint: {
          "fill-color": TIDELINE_COLORS.shoal,
        },
      },
      {
        id: "chart-boundaries",
        type: "line",
        source: "protomaps",
        "source-layer": "boundaries",
        minzoom: 6,
        paint: {
          "line-color": TIDELINE_COLORS.boundaryLine,
          "line-width": 0.9,
          "line-dasharray": [4, 2],
        },
      },
      {
        id: "chart-roads",
        type: "line",
        source: "protomaps",
        "source-layer": "roads",
        minzoom: 9,
        paint: {
          "line-color": TIDELINE_COLORS.roadLine,
          "line-width": ["interpolate", ["linear"], ["zoom"], 9, 0.5, 14, 1.4, 16, 2.2],
          "line-opacity": 0.72,
        },
      },
      // 6. Dynamic graticule
      {
        id: "chart-graticule-lines",
        type: "line",
        source: "graticule",
        filter: ["==", ["get", "kind"], "line"],
        paint: {
          "line-color": TIDELINE_COLORS.line,
          "line-width": 1,
          "line-opacity": 0.7,
        },
      },
      {
        id: "chart-graticule-labels",
        type: "symbol",
        source: "graticule",
        filter: ["==", ["get", "kind"], "label"],
        layout: {
          "text-field": ["get", "label"],
          "text-font": ["Noto Sans Regular"],
          "text-size": 10,
        },
        paint: {
          "text-color": TIDELINE_COLORS.muted,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1,
        },
      },
      // 7. NOAA hydrographic labels (live-converted client-side between ft and m)
      {
        id: "chart-noaa-depcnt-labels",
        type: "symbol",
        source: "noaa",
        "source-layer": "depcnt",
        minzoom: 11,
        filter: ["has", "VALDCO"],
        layout: {
          "symbol-placement": "line",
          "symbol-spacing": 320,
          "text-field": noaaContourTextField(depthUnit),
          "text-font": ["Noto Sans Regular"],
          "text-size": 10,
        },
        paint: {
          "text-color": TIDELINE_COLORS.slate,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.5,
          "text-opacity": 0.88,
        },
      },
      {
        id: "chart-noaa-drgare-labels",
        type: "symbol",
        source: "noaa",
        "source-layer": "drgare",
        minzoom: 12,
        filter: ["any", ["has", "DRVAL1"], ["has", "OBJNAM"]],
        layout: {
          "text-field": noaaDredgedTextField(depthUnit),
          "text-font": ["Noto Sans Regular"],
          "text-size": 10,
        },
        paint: {
          "text-color": TIDELINE_COLORS.slate,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.2,
          "text-opacity": 0.88,
        },
      },
      {
        id: "chart-noaa-soundings",
        type: "symbol",
        source: "noaa",
        "source-layer": "soundg",
        minzoom: 12,
        filter: ["has", "VALSOU"],
        layout: {
          "text-field": noaaSoundingTextField(depthUnit),
          "text-font": ["Noto Sans Regular"],
          "text-size": ["interpolate", ["linear"], ["zoom"], 12, 9.5, 14, 10.5],
          "text-padding": ["interpolate", ["linear"], ["zoom"], 12, 10, 14, 5],
        },
        paint: {
          "text-color": TIDELINE_COLORS.slate,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.2,
          "text-opacity": 0.9,
        },
      },
      {
        id: "chart-noaa-seabed",
        type: "symbol",
        source: "noaa",
        "source-layer": "sbdare",
        minzoom: 13,
        filter: ["has", "NATSUR"],
        layout: {
          "text-field": noaaSeabedTextField(),
          "text-font": ["Noto Sans Regular"],
          "text-size": 10,
          "text-letter-spacing": 0.05,
          "text-padding": 8,
        },
        paint: {
          "text-color": TIDELINE_COLORS.muted,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.2,
          "text-opacity": 0.9,
        },
      },
      // 8. Global and regional water/place labels
      {
        id: "global-marine-labels",
        type: "symbol",
        source: "global",
        "source-layer": "ocean",
        maxzoom: 7,
        filter: ["==", ["get", "kind"], "marine_label"],
        layout: {
          "text-field": ["get", "name"],
          "text-font": ["Noto Sans Regular"],
          "text-size": 11,
          "text-letter-spacing": 0.14,
        },
        paint: {
          "text-color": TIDELINE_COLORS.waterLabel,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.2,
        },
      },
      {
        id: "global-place-labels",
        type: "symbol",
        source: "global",
        "source-layer": "places",
        maxzoom: 6,
        filter: ["has", "name"],
        layout: {
          "text-field": ["get", "name"],
          "text-font": ["Noto Sans Regular"],
          "text-size": 11,
        },
        paint: {
          "text-color": TIDELINE_COLORS.slate,
          "text-halo-color": TIDELINE_COLORS.land,
          "text-halo-width": 1.1,
        },
      },
      {
        id: "chart-water-labels",
        type: "symbol",
        source: "protomaps",
        "source-layer": "water",
        minzoom: 6,
        filter: ["has", "name"],
        layout: {
          "text-field": ["get", "name"],
          "text-font": ["Noto Sans Regular"],
          "text-size": 12,
          "text-letter-spacing": 0.12,
        },
        paint: {
          "text-color": TIDELINE_COLORS.waterLabel,
          "text-halo-color": TIDELINE_COLORS.deep,
          "text-halo-width": 1.1,
        },
      },
      {
        id: "chart-place-labels",
        type: "symbol",
        source: "protomaps",
        "source-layer": "places",
        minzoom: 6,
        filter: ["has", "name"],
        layout: {
          "text-field": ["get", "name"],
          "text-font": ["Noto Sans Regular"],
          "text-size": 12,
        },
        paint: {
          "text-color": TIDELINE_COLORS.slate,
          "text-halo-color": TIDELINE_COLORS.land,
          "text-halo-width": 1.1,
        },
      },
    ],
  };
}

function setUnitGlobalsAndUi(unit) {
  currentUnit = unit === "m" ? "m" : "ft";
  window.__depthUnit = currentUnit;
  window.__mapUnit = currentUnit;
  document.documentElement.dataset.activeUnit = currentUnit;

  const buttons = document.querySelectorAll("button[data-unit]");
  for (const btn of buttons) {
    const isActive = btn.dataset.unit === currentUnit;
    btn.setAttribute("aria-pressed", String(isActive));
    btn.classList.toggle("active", isActive);
  }

  const readout = document.getElementById("depth-unit-readout");
  if (readout) {
    readout.textContent =
      currentUnit === "ft" ? "Depths in feet (MLLW)" : "Depths in meters (MLLW)";
  }

  const labels = DEPTH_BAND_LABELS[currentUnit];
  for (let i = 0; i < labels.length; i += 1) {
    const el = document.querySelector(`[data-band="${i}"]`);
    if (el) el.textContent = labels[i];
  }
}

/**
 * Switch depth display units between feet and meters strictly client-side.
 * Updates MapLibre layout text-field expressions without refetching tiles.
 */
export function setDepthUnit(unit) {
  setUnitGlobalsAndUi(unit);
  if (!activeMap || !activeMap.isStyleLoaded || !activeMap.isStyleLoaded()) {
    // Style may still be initializing; apply immediately once style loads.
    if (activeMap && activeMap.getLayer) {
      applyDepthExpressions(activeMap, currentUnit);
    }
    return;
  }
  applyDepthExpressions(activeMap, currentUnit);
}

function applyDepthExpressions(map, unit) {
  try {
    if (map.getLayer("chart-noaa-depcnt-labels")) {
      map.setLayoutProperty("chart-noaa-depcnt-labels", "text-field", noaaContourTextField(unit));
    }
    if (map.getLayer("chart-noaa-soundings")) {
      map.setLayoutProperty("chart-noaa-soundings", "text-field", noaaSoundingTextField(unit));
    }
    if (map.getLayer("chart-noaa-drgare-labels")) {
      map.setLayoutProperty("chart-noaa-drgare-labels", "text-field", noaaDredgedTextField(unit));
    }
  } catch {
    // Ignore transient errors before style layers finish initializing.
  }
}

function updateCameraReadout(map) {
  const readout = document.getElementById("camera-readout");
  if (!readout || !map) return;
  const center = map.getCenter();
  const zoom = map.getZoom();
  const latHemi = center.lat >= 0 ? "N" : "S";
  const lonHemi = center.lng >= 0 ? "E" : "W";
  readout.textContent = `z${zoom.toFixed(1)} · ${Math.abs(center.lat).toFixed(4)}°${latHemi}, ${Math.abs(center.lng).toFixed(4)}°${lonHemi}`;
}

function updateGraticuleSource(map) {
  const source = map.getSource("graticule");
  if (!source || typeof source.setData !== "function") return;
  const b = map.getBounds();
  if (!b) return;
  source.setData(
    buildGraticule(
      {
        west: b.getWest(),
        south: b.getSouth(),
        east: b.getEast(),
        north: b.getNorth(),
      },
      map.getZoom(),
    ),
  );
}

function showManifestError(message) {
  const panel = document.getElementById("manifest-error");
  const detail = document.getElementById("manifest-error-detail");
  if (detail) {
    detail.textContent = `Manifest error: ${message}`;
  }
  if (panel) {
    panel.hidden = false;
  }
}

function hideManifestError() {
  const panel = document.getElementById("manifest-error");
  if (panel) {
    panel.hidden = true;
  }
}

function showTileDegradedNotice(sourceId, message) {
  const notice = document.getElementById("tile-degraded-notice");
  if (!notice) return;
  if (sourceId) {
    degradedSources.add(sourceId);
  }
  const sourceSummary =
    degradedSources.size > 0 ? ` (${Array.from(degradedSources).join(", ")})` : "";
  notice.textContent =
    `Degraded chart tiles${sourceSummary}: ${message || "some regional tiles are temporarily unavailable"}. Showing available basemap layers.`;
  notice.hidden = false;
}

function hideTileDegradedNotice() {
  degradedSources = new Set();
  const notice = document.getElementById("tile-degraded-notice");
  if (notice) {
    notice.hidden = true;
    notice.textContent = "";
  }
}

function updateAttributionAndMetadata(manifest, assets) {
  const editionBadge = document.getElementById("manifest-edition");
  if (editionBadge && manifest.edition) {
    editionBadge.textContent = `Edition ${manifest.edition} · V5.1 Tideline`;
  }

  const warningEl = document.querySelector("[data-testid='not-for-navigation']");
  const encWarning = assets.noaa?.rights?.display_warning;
  if (warningEl && typeof encWarning === "string" && encWarning.toLowerCase().includes("not for navigation")) {
    warningEl.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = "Not for navigation";
    warningEl.append(strong, ` — ${encWarning.replace(/^Not for navigation\.?\s*/i, "")}`);
  }

  const creditsEl = document.getElementById("chart-credits");
  if (creditsEl) {
    const parts = [];
    for (const key of ["global", "protomaps", "noaa"]) {
      const attr = assets[key]?.rights?.attribution;
      const lic = assets[key]?.rights?.license;
      if (attr) {
        const entry = lic && !attr.includes(lic) && lic.includes("ODbL") ? `${attr} (${lic})` : attr;
        if (!parts.includes(entry)) parts.push(entry);
      }
    }
    if (parts.length > 0) {
      creditsEl.textContent = parts.join(" · ");
    }
  }
}

function ensurePmtilesProtocol() {
  if (pmtilesProtocolRegistered) return;
  if (!window.maplibregl || !window.pmtiles) {
    throw new Error("MapLibre GL JS or PMTiles library failed to load.");
  }
  const protocol = new window.pmtiles.Protocol();
  window.maplibregl.addProtocol("pmtiles", protocol.tile);
  pmtilesProtocolRegistered = true;
}

function syncActivePresetForView(view) {
  const presetButtons = document.querySelectorAll("button[data-preset]");
  let matchedBtn = null;
  if (view && Number.isFinite(view.lon) && Number.isFinite(view.lat) && Number.isFinite(view.zoom)) {
    for (const btn of presetButtons) {
      const lon = parseFinite(btn.dataset.lon);
      const lat = parseFinite(btn.dataset.lat);
      const zoom = parseFinite(btn.dataset.zoom);
      if (
        lon !== null &&
        lat !== null &&
        zoom !== null &&
        Math.abs(view.lon - lon) <= 0.005 &&
        Math.abs(view.lat - lat) <= 0.005 &&
        Math.abs(view.zoom - zoom) <= 0.25
      ) {
        matchedBtn = btn;
        break;
      }
    }
  }
  for (const btn of presetButtons) {
    const isActive = btn === matchedBtn;
    btn.classList.toggle("active", isActive);
    if (isActive) {
      btn.setAttribute("aria-current", "location");
    } else {
      btn.removeAttribute("aria-current");
    }
  }
}

function wireControls() {
  const unitButtons = document.querySelectorAll("button[data-unit]");
  for (const btn of unitButtons) {
    btn.addEventListener("click", () => {
      setDepthUnit(btn.dataset.unit || "ft");
    });
  }

  const presetButtons = document.querySelectorAll("button[data-preset]");
  for (const btn of presetButtons) {
    btn.addEventListener("click", () => {
      const lon = parseFinite(btn.dataset.lon);
      const lat = parseFinite(btn.dataset.lat);
      const zoom = parseFinite(btn.dataset.zoom);
      if (lon === null || lat === null || zoom === null) return;
      for (const peer of presetButtons) {
        const isActive = peer === btn;
        peer.classList.toggle("active", isActive);
        if (isActive) {
          peer.setAttribute("aria-current", "location");
        } else {
          peer.removeAttribute("aria-current");
        }
      }
      if (activeMap) {
        activeMap.jumpTo({ center: [lon, lat], zoom });
      }
    });
  }

  const retryBtn = document.getElementById("manifest-retry-btn");
  if (retryBtn) {
    retryBtn.addEventListener("click", () => {
      void initPreview();
    });
  }
}

export async function initPreview() {
  hideManifestError();
  hideTileDegradedNotice();

  const { view, unit, manifestParam } = parseViewFromLocation(window.location);
  setUnitGlobalsAndUi(unit);
  syncActivePresetForView(view);

  let resolved;
  try {
    resolved = await resolveBasemapManifest(manifestParam || DEFAULT_MANIFEST_URL, window.location.href);
  } catch (err) {
    showManifestError(err instanceof Error ? err.message : String(err));
    return null;
  }

  updateAttributionAndMetadata(resolved.manifest, resolved.assets);

  try {
    ensurePmtilesProtocol();
  } catch (err) {
    showManifestError(err instanceof Error ? err.message : String(err));
    return null;
  }

  if (activeMap) {
    try {
      activeMap.remove();
    } catch {
      // Ignore cleanup error during retry.
    }
    activeMap = null;
  }

  const style = buildTidelineStyle(resolved.assets, currentUnit);
  const map = new window.maplibregl.Map({
    container: "map",
    style,
    center: [view.lon, view.lat],
    zoom: view.zoom,
    minZoom: 0,
    maxZoom: 18,
    fadeDuration: 0,
    refreshExpiredTiles: false,
    preserveDrawingBuffer: true,
    canvasContextAttributes: {
      antialias: false,
      preserveDrawingBuffer: true,
    },
    attributionControl: false,
    transformRequest: (url) => ({
      url,
      credentials: "omit",
    }),
  });

  activeMap = map;
  window.__map = map;
  window.map = map;
  window.__manifest = resolved.manifest;
  window.__setDepthUnit = setDepthUnit;

  map.addControl(new window.maplibregl.NavigationControl({ showCompass: true }), "top-right");
  map.addControl(new window.maplibregl.ScaleControl({ maxWidth: 120, unit: "nautical" }), "bottom-right");

  map.on("load", () => {
    applyDepthExpressions(map, currentUnit);
    updateGraticuleSource(map);
    updateCameraReadout(map);
  });

  map.on("moveend", () => {
    updateGraticuleSource(map);
    updateCameraReadout(map);
    try {
      const c = map.getCenter();
      const z = map.getZoom().toFixed(2);
      const nextHash = `#${z}/${c.lat.toFixed(4)}/${c.lng.toFixed(4)}`;
      if (window.location.hash !== nextHash) {
        window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${nextHash}`);
      }
    } catch {
      // History updates are optional in restricted browser contexts.
    }
  });

  map.on("error", (ev) => {
    const errObj = ev && ev.error ? ev.error : null;
    const rawMsg =
      (errObj && (errObj.message || String(errObj))) ||
      (ev && ev.status ? `HTTP ${ev.status}` : "Tile request failed");
    const sourceId = ev && ev.sourceId ? String(ev.sourceId) : "";
    showTileDegradedNotice(sourceId, rawMsg);
  });

  updateCameraReadout(map);
  return map;
}

if (typeof window !== "undefined" && typeof document !== "undefined") {
  wireControls();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      void initPreview();
    });
  } else {
    void initPreview();
  }
}
