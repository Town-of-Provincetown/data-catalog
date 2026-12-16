# Town of Provincetown Shared MapLibre Client (`maps/client/`)

Zero-build browser and Node ES modules providing verified horizontal coordinate
transforms, v1 map manifest loading, MapLibre source resolution, four
switchable cartographic styles, layer controls, legends, stable-ID feature
inspection, shareable view URLs, and a standalone accessible browser viewer for
Town of Provincetown coastal map consumers (`#202`, `#203`, `#204`).

## Modules

### `#202` — Coordinate Transforms & Catalog Resolver
- **`coords.mjs`** — Pure-JS horizontal coordinate transforms between
  `EPSG:4326` (WGS84), `EPSG:3857` (Spherical Web Mercator), `EPSG:2249`
  (Massachusetts State Plane Mainland US Survey Feet), `EPSG:26986`
  (Massachusetts State Plane Mainland meters), and the MacMillan Town World and
  Pier Local frames (`E0 = 1013485.78 ftUS`, `N0 = 2846356.57 ftUS`,
  `S0 = 291.05 ftUS`, `AZ = 129.2025 deg`).
  - Embeds the complete public-domain NOAA/NGS New England HARN datum shift
    grid (`us_noaa_nehpgn.tif`, `25 x 25` float32 LE bilinear grid covering
    `lon [-75.0, -69.0]`, `lat [40.0, 46.0]` at `0.25 deg` spacing; GeoTIFF
    SHA-256 `e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d`)
    with 10-step fixed-point inversion (`WGS84 -> NAD83`) and zero-shift
    fallback outside New England matching PROJ.
  - Uses exact US Survey Feet (`1200 / 3937` m) horizontally so Provincetown
    coordinates match surveyed landmarks in `standards/reference/control-points.json`
    within `<= 0.001 ftUS` and `<= 1e-7 deg`.
- **`resolver.mjs`** — Strict `schema_version: 1` manifest parser and loader
  (`parseManifest`, `validateManifest`, `loadManifest`), MapLibre source
  resolver (`createCatalogResolver`, `CatalogResolver`), idempotent
  `pmtiles://` protocol registration (`registerPmtilesProtocol`), layer
  lifecycle manager (`createLayerManager`, `LayerManager`), and stable-ID
  selection controller (`createFeatureSelector`).
  - Follows live pointer files (`current.json`) supporting `manifest_url`,
    `manifest_path`, and `manifest_key`.
  - Rejects unsupported `schema_version` values, non-public assets, hosted
    assets with `rights.redistribution === "prohibited"`, missing hosted
    checksums or sizes, path traversal, candidate/restricted zones, and
    disallowed hosts.
  - Flags non-MapLibre structured JSON indexes (`local.address-index`) and
    binary numeric grids (`marine.harbor-depth`) as `mapLibreCompatible: false`.

### `#203` — Four Switchable Styles & Pinned Live Manifest
- **`styles.mjs`** — Builds valid MapLibre Style Spec v8 documents via
  `buildStyle(styleId, options)` (`DEFAULT_STYLE_ID = 'forecast'`,
  `STYLE_IDS = ['forecast', 'nautical', 'satellite', 'terrain']`), exposes
  attribution and warning metadata via `STYLE_CATALOG` / `getStyleMetadata()`,
  toggles Nautical sounding units client-side (`applyDepthUnit(map, 'ft'|'m')`)
  with zero tile refetch, and provides imagery/relief outage URL matchers
  (`isImageryProviderUrl`, `isReliefProviderUrl`).
  - **`forecast` (default)**: Muted coastal vector palette with explicit
    `weather-overlay-anchor` strictly beneath all haloed `symbol` label layers
    and zoom-tiered road label deduplication (`text-allow-overlap: false`).
  - **`nautical`**: Tideline-style NOAA ENC chart (`basemap.nautical-shoals`
    `z0-9` + `basemap.nautical-enc-detail` `z10-14` + Protomaps NE `earth`
    above bathymetry + USCG `nav_aids`) carrying mandatory `"Not for navigation"`
    warnings.
  - **`satellite`**: Direct-access `#200` NASA GIBS BlueMarble (`z0-8`), EOX
    s2cloudless (`z7-13`), and MassGIS Spring 2023 orthoimagery (`z14-18`,
    bounds `[-70.2585, 42.023, -70.1393, 42.0902]`) layered over always-present
    muted vector coastline/land/water/labels with instant vector fallback and
    Spring 2023 ortho water-level disclaimer (`+4.35 ft NAVD88`, not a tide gauge).
  - **`terrain`**: Fused NAVD88 topobathymetry shaded relief and Terrarium
    hillshade over vector coastline and labels retained under relief tile outages.
- **`browser/maps/manifest.json`** — `#191`-validated live manifest aligned
  with published Railway edition `2026-12-16.5` (4 M3 basemaps, 7 M4 hosted
  assets, and 3 `#200` direct-access imagery descriptors).

### `#204` — Controls, Legends, Inspector, Shareable Views & Standalone Viewer
- **`controls.mjs`** — Seven strictly monotonic camera presets (`CAMERA_PRESETS`:
  `north-atlantic` through `street`), dynamic layer/legend/attribution state
  controller (`createLayerControlState`), unit conversion and formatting
  (`convertUnit`, `formatMeasurement`, `formatDepth`), PII-stripped null-safe
  stable-ID feature inspector (`formatInspectorFeature`), deterministic
  overlapping click picker (`selectFeatureAtPoint`, `rankOverlappingFeatures`),
  and XSS/prototype-pollution-safe shareable URL state codec (`encodeViewState`,
  `decodeViewState`).
- **`index.mjs`** — Top-level `createCatalogMap()` lifecycle controller with
  serialized style-switch queueing (coalescing rapid clicks cleanly while
  preserving camera, overlays, depth unit, selection, and time cursor),
  `webglcontextlost`/`webglcontextrestored` recovery, Satellite 503/offline and
  Terrain 404/503 vector fallback, and reduced-motion extension hooks
  (`getWindRenderMode()`, `registerOverlayExtension()`).
- **`browser/maps/{index.html,app.mjs,styles.css}`** — Standalone accessible
  MapLibre GL JS `5.1.0` + `pmtiles` `4.2.1` viewer exposing `window.__mapsApp`,
  `window.__map`, `data-wind-mode`, keyboard (`Tab`/`Escape`) and mobile
  (`390x844`) responsive controls, and automatic local fallback canvas when
  offline.

## Mirror & Downstream Consumer Pin-Sync Policy

1. Every `.mjs` module under `maps/client/` (`coords.mjs`, `resolver.mjs`,
   `styles.mjs`, `controls.mjs`, `index.mjs`) MUST remain byte-for-byte
   identical to its mirror under `browser/maps/`.
2. All imports between modules MUST use strictly sibling relative paths (`./`)
   so GitHub Pages (`/maps/index.html`) and repository-root checkouts
   (`/browser/maps/index.html`) load identically without a build step.
3. Downstream browser consumers (such as `Town-of-Provincetown/tools`) vendor
   byte-identical copies of these modules together with their exact SHA-256
   digests and source `data-catalog` `production` commit SHA in `catalog-pin.json`.
