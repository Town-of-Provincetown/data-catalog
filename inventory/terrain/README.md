# `terrain` (`#22`) — MacMillan Terrain and Coastal Structures Survey

- **Target repository**: `Town-of-Provincetown/macmillan`
- **Inspected revisions**: `origin/prod` `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0` (`origin/main` `501ac42a85657de0b0e541d6511b099fa470f9f4` differs only in test harness paths; `pipeline/build_terrain.py` and `public/data/terrain/` are identical)
- **Key source files**: `pipeline/build_terrain.py`, `src/core/coords.ts`, `src/town/terrain.ts`, `src/town/coastalStructures.ts`, `public/data/terrain/manifest.json`, `public/data/terrain/coastal_structures.json`

## Owned Products

| Catalog ID | Edition | Role / Dist | Consumers | Upstream Source |
| --- | --- | --- | --- | --- |
| `terrain.elevation` | `2026-12-14.1` | `source` / `reference` | `terrain`, `built`, `flood`, `marine`, `pack`, `wind` | USGS 3DEP 1m `MA_CentralEastern_2021_B21` (7 tiles) |
| `terrain.topobathy` | `2026-12-14.1` | `derived` / `file` (`lod_tiles.csv`) | `terrain`, `built`, `flood`, `marine`, `pack`, `wind` | Fused USGS 3DEP + NOAA CUDEM 2021v1 + CCS pier crop |
| `coast.structures` | `2026-12-14.1` | `derived` / `file` (`coastal_structures.geojson`) | `terrain`, `built`, `flood`, `marine`, `pack`, `wind` | OSM coastal ways + USGS 3DEP 1m crest sampling |

## Canonical Town World Frame & Vertical Datum Notes

- **Horizontal CRS**: `EPSG:2249` (NAD83 / Massachusetts Mainland, `US survey foot = 1200/3937 m`).
- **Local Origin & Pier Frame**:
  - `E0 = 1013485.78` ft, `N0 = 2846356.57` ft (`+X = E - E0` East, `-Z = N - N0` North, `+Y = elevation` NAVD88 ft).
  - MacMillan Pier local frame: `S0 = 291.05`, `AZ_DEG = 129.2025`.
- **International Foot vs US Survey Foot Discrepancy**:
  - `build_terrain.py` and `coords.ts` convert vertical meters to feet with `M_TO_FT = 3.280839895` (`1 / 0.3048`, international foot) rather than `3937 / 1200 = 3.280833333...` (`~2.0 ppm`).
  - Horizontal coordinates in `coords.ts` (`lonLatToStatePlane2249`) correctly use `LCC_M_TO_FTUS = 3937 / 1200`.
- **Vertical Datum Assumption**:
  - Runtime terrain elevations and `water_depth_grid.bin` are in **NAVD88 ft** (`scale = 0.02 ft`, `offset = 0.0`, `nodata = -32768`, little-endian `int16`).
  - `build_terrain.py` converts `ccsBathy` and coastal structure MLW displays using the local assumption `NAVD88_IN_MLW = 4.95` ft (`elev_MLLW = elev_NAVD88 + 5.28` in `coords.ts`), flagged in `#5` as an unverified local assumption not to be applied town-wide without tidal datum verification.
  - Because `terrain.bathymetry-survey` (`bathy` `#14`) is cross-datum/candidate, it is referenced via `inventory/terrain/dependencies.json:reads` rather than `record.parents` to preserve vertical datum compatibility in `scripts/catalog/checks.py:geospatial()`.

## Fusion Priority, Seams, Breaklines, and LOD Resampling

1. **USGS Hydro-Flattening Removal**: Flat ocean/bay pixels in 7 USGS 1m tiles (UTM 19N `EPSG:26919`, NAVD88 m) are cleared to nodata before warping to `EPSG:2249`.
2. **Master 3.125 ft Grid (`core_fused_3ft_ftnavd88.tif`)**:
   - Base: NOAA CUDEM 2021v1 (1/9 arc-sec & 1/3 arc-sec, `EPSG:4269`, NAVD88 m * `M_TO_FT`).
   - Blend USGS 1m: weight `1.0` above `+1.5 ft NAVD88` or on coastal breakline corridors; linear ramp across `[-3.5, +1.5] ft`.
   - Blend CCS 2025 pier crop (`macmillan_pier.json` `ccsBathy` + under-pier dredged shadow) over `X in [-350, 1750], Z in [-850, 1350]` with 24 ft inward ramp.
3. **Crest-Preserving LOD Pyramid**:
   - Fencepost vertex sampling (`x(col) = xMin + col * dx`, `dx = tileWidthFt / (nx - 1)`), preserving `cell_max` on breakline corridors and `0.85 * max + 0.15 * p90` on low coastal barriers (`cell_min < 6`, `cell_max in [2, 20]`).
   - **LOD0**: 1x1 (`257x257`, `dx = 250 ft`, `64,000x64,000 ft` over `X[-36000,28000] Z[-30000,34000]`).
   - **LOD1**: 4x3 = 12 tiles (`129x129`, `dx = 62.5 ft`, `8,000x8,000 ft` over `X[-20000,12000] Z[-14000,10000]`).
   - **LOD2**: 5x3 = 15 tiles (`161x161`, `dx = 25.0 ft`, `4,000x4,000 ft` over `X[-8000,12000] Z[-6000,6000]`).
   - **`water_depth_grid.bin`**: `256x256` Int16 bilinearly resampled from LOD0 (`seabed_elevation_navd88_ft`).

## Old-to-New ID Mapping (V2 Handoff)

| Legacy MacMillan Asset / Source | Catalog ID | Edition |
| --- | --- | --- |
| `USGS_TILES` (`MA_CentralEastern_2021_B21`), `usgs_clean_mosaic.vrt` | `terrain.elevation` | `2026-12-14.1` |
| `public/data/terrain/lod{0,1,2}/*.{bin,webp}`, `water_depth_grid.bin`, `terrain/manifest.json` | `terrain.topobathy` | `2026-12-14.1` |
| `public/data/terrain/coastal_structures.json` | `coast.structures` | `2026-12-14.1` |

## Gaps Reported to `#2`

- `--local-ccs <geotiff>` override supports local staff bathymetry files, whereas the published bundle uses the `macmillan_pier.json` crop (`terrain.bathymetry-survey` reconciliation in `#14`).
- `terrain.topobathy` `water_depth_grid.bin` is labeled "water depth" in filename while storing **seabed elevation in ft NAVD88** (`waterDepthFt = waterLevelNavd88Ft - elevNavd88Ft`).
