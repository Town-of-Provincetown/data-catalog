# Town of Provincetown Shared MapLibre Client (`maps/client/`)

Zero-build browser and Node ES modules providing coordinate transformations,
v1 map manifest loading, MapLibre source resolution, layer lifecycle management,
and stable-ID feature selection for Provincetown coastal map consumers.

## Modules (`#202`)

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
    within `<= 0.001 ftUS` and `<= 1e-7 deg` (eliminating the `+6.043 ft`
    international-foot shift and the `0.56 ft` omitted-datum-shift drift).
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
  - Recognizes structured non-GeoJSON payloads (`local.address-index` with
    `encoding: "json"`, `numeric_grid` binaries) as `mapLibreCompatible: false`
    so they are never passed raw into MapLibre `addSource(..., { type: "geojson" })`.

## Browser Mirror & Relative Import Invariant

Every `.mjs` module under `maps/client/` is mirrored byte-for-byte into
`browser/maps/` and imports sibling modules strictly via `./` relative paths so
GitHub Pages (`/maps/...`) and repository-root (`/browser/maps/...`) checkouts
behave identically without a build step.
