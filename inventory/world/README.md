# `world` (`#21`) — MacMillan Globe and Approach Imagery Survey

- **Target repository**: `Town-of-Provincetown/macmillan`
- **Inspected revisions**:
  - `origin/prod`: `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`
  - `origin/main`: `501ac42a85657de0b0e541d6511b099fa470f9f4` (diff in `src/ui/world.ts`: `webglcontextlost` cleanup via `destroyWorld()`, `destroyed` guards on MapLibre event handlers; tile sources and URLs unchanged)
- **Key source files**: `src/ui/world.ts`, `pipeline/earth.py`, `scripts/build_approach_imagery.mjs`, `src/ui/approachImagery.json`, `src/ui/approachLoader.ts`, `public/data/earth/approach/manifest.json`

## Owned Products

| Catalog ID | Edition | Role / Dist | Consumers | Upstream Source |
| --- | --- | --- | --- | --- |
| `imagery.satellite` | `2026-12-14.1` | `service` / `service` | `world`, `terrain`, `pack`, `chart`, `qgis` | NASA GIBS `BlueMarble_ShadedRelief_Bathymetry` + EOX `s2cloudless_3857` |
| `imagery.aerial` | `2026-12-14.1` | `source` / `reference` | `world`, `terrain`, `pack`, `chart`, `qgis` | MassGIS Spring 2023 `orthos2023` + MacMillan approach WebP builder |

## Provider Terms: Service vs Cache vs Redistribution

1. **NASA GIBS Blue Marble (`BlueMarble_ShadedRelief_Bathymetry`)**:
   - **Online service**: Public WMTS (`GoogleMapsCompatible_Level8`, z3–z8) and WMS (`EPSG:3857`) without credentials.
   - **Local cache / bundle**: `pipeline/earth.py` downloads 21 z0–z2 tiles (`{z}-{x}-{y}.jpg`) and 2 regional WMS excerpts (`northeast.jpg`, `cape.jpg`) into `public/data/earth/` for offline startup.
   - **Redistribution**: Public domain imagery with NASA Earthdata attribution.
2. **EOX EOxCloudless (`s2cloudless_3857`)**:
   - **Online service**: Public WMTS (`tiles.maps.eox.at/wmts/1.0.0/s2cloudless_3857/default/g/{z}/{y}/{x}.jpg`, z7–z13).
   - **Local cache / bundle**: **Not cached** in `public/data/` or `.cache/`; streamed on demand in `src/ui/world.ts`.
   - **Redistribution**: CC BY 4.0 (EOX IT Services GmbH); service record prohibits bulk redistribution.
3. **MassGIS Spring 2023 Orthoimagery (`orthos2023/MapServer`)**:
   - **Online service**: Public ArcGIS Online tile service (`hGdibHYSPO59RG1h/orthos2023/MapServer/tile/{z}/{ty}/{tx}`).
   - **Local cache**: `.cache/gis/orthos/{z}/{y}/{x}.jpg` (local-only, gitignored, `.missing` markers for 404 offshore tiles).
   - **Bundled derivatives**: `pipeline/build_terrain.py` warps z14/z16/z17 tiles to `public/data/terrain/lod*/lod*_r*_c*.webp`; `scripts/build_approach_imagery.mjs` renders 9 feathered WebP approach tiles (`town` 2x2, `waterfront` 2x2, `pier` 1x1) at fixed `+4.35 ft NAVD88` water level.

## Globe, Cape, and Waterfront Transitions

- **Home globe**: Center `[-58, 32]`, zoom computed from viewport aspect (`homeZoom()`), offline fallback `earth/{z}-{x}-{y}.jpg` (z0–z2).
- **Regional mosaics**: `northeast.jpg` (`[-95, 23, -45, 59]`, zoom 4) and `cape.jpg` (`[-73, 40, -67, 44]`, zoom 7) drawn with radial alpha feathering (`0.45r` to `0.98r`).
- **Approach WebPs**:
  - `town` (4 tiles, 1024x768): `X in [-20000, 12000]`, `Z in [-14000, 10000]` (z 9.0–12.5, fade 9.2–10.2)
  - `waterfront` (4 tiles, 1024x768): `X in [-4500, 4500]`, `Z in [-3375, 3375]` (z 10.5–14.0, fade 10.7–11.7)
  - `pier` (1 tile, 1024x1024): `X in [-900, 1500]`, `Z in [-800, 1600]` (z 12.0–16.0, fade 12.2–13.2)
- **Handoff bounds (`inProvincetownHandoffBounds`)**: `X in [-19500, 11500]`, `Z in [-13500, 9500]`, `groundRadiusFt <= 14500`, `PIER_CENTER_XZ = {x: 325, z: 240}`, meridian convergence `gridConvergenceRad(lng)` using exact NAD83 / MA Mainland LCC constants.

## Old-to-New ID Mapping (V2 Handoff)

| Legacy MacMillan Asset / Source | Catalog ID | Edition |
| --- | --- | --- |
| `NASA_TILES`, `SENTINEL_TILES`, `public/data/earth/{z}-{x}-{y}.jpg`, `cape.jpg`, `northeast.jpg` | `imagery.satellite` | `2026-12-14.1` |
| `MASSGIS_ORTHO_BASE`, `public/data/earth/approach/*.webp`, `approach/manifest.json` | `imagery.aerial` | `2026-12-14.1` |

## Gaps Reported to `#2`

- `approach/manifest.json` does not carry cryptographic SHA-256 digests of the 9 approach WebPs or explicit source-imagery capture dates per tile; V2 should pin provenance metadata and offline fallback smoke checks.
