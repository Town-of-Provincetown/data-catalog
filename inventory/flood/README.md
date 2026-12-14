# `flood` (`#24`) — MacMillan Flood Comparison and Exposure Survey

- **Target repository**: `Town-of-Provincetown/macmillan`
- **Inspected revisions**: `origin/prod` `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0` (`origin/main` `501ac42a85657de0b0e541d6511b099fa470f9f4` updates `floodComparison.ts` UI and test harnesses; `pipeline/build_flood_layers.py` and `public/data/flood/` are identical)
- **Key source files**: `pipeline/build_flood_layers.py`, `src/sim/floodEngine.ts`, `src/sim/scenarios.ts`, `src/sim/exposure.ts`, `src/sim/stormExercise.ts`, `src/ui/floodComparison.ts`, `public/data/flood/manifest.json`

## Owned Products

| Catalog ID | Edition | Role / Dist | Consumers | Upstream Source |
| --- | --- | --- | --- | --- |
| `flood.reach` | `2026-12-14.1` | `derived` / `file` (`flood_grid_specs.json`) | `flood`, `wind`, `pack` | `terrain.topobathy` 3.125 ft DEM -> 62.5 ft `town` & 31.25 ft `core` |
| `flood.scenarios` | `2026-12-14.1` | `derived` / `file` (`flood_scenarios.json`, `synthetic: true`) | `flood`, `wind`, `pack` | Hypothetical barrier interventions + 6-hr storm exercise |
| `flood.exposure` | `2026-12-14.1` | `derived` / `file` (`exposure_benchmarks.csv`) | `flood`, `wind`, `pack` | `flood.reach` + `property.buildings` + `infrastructure.roads` |
| `flood.reference` | `2026-12-14.1` | `source` / `reference` | `flood`, `wind`, `pack` | FEMA NFHL Layer 28 + MA CZM MC-FRM (2030/2050/2070) |

## Baseline Grid Decoding & Verification

- **Grid geometry**: Both `town` (`62.5 ft` spacing, `X[-20000,12000]`, `Z[-14000,10000]`) and `core` (`31.25 ft` spacing, `X[-8000,8000]`, `Z[-6000,6000]`) are `512x384` row-major grids (`row 0 = zMin` North, `col 0 = xMin` West).
- **Cell center formula**: `x(col) = xMin + (col + 0.5) * dx`, `z(row) = zMin + (row + 0.5) * dz`.
- **Encoding**:
  - `dem_*.bin`, `reach_baseline_*.bin`, `scenarios/*.bin`: little-endian `int16`, `scale = 0.02 ft`, `offset = 0.0`, `nodata = -32768`, **NAVD88 ft** (`0` nodata cells in baseline grids).
  - `compound_pits_*.bin`: `uint8`, `scale = 0.1 ft` (clamped `[0.0, 25.5]` ft).
  - `mcfrm_{2030,2050,2070}_*.bin`: `uint8`, `scale = 0.1 ft`, `0 = dry`, `255 = open-water sentinel`.
- **Disconnected depression check**: `31,916` cells in `town` have `reach_baseline_town - dem_town > 2.0 ft` (e.g., cell `(1, 198)` at `(-7593.75, -13906.25)` where `dem = -43.16 ft` vs `reach = -41.08 ft`), confirming inland barriers block passive flooding below the crest elevation.
- **Intervention difference check**: `2,052` cells in `town` have `scenarios/all_town - reach_baseline_town > 0.5 ft` (max delta `+19.16 ft` NAVD88).

## Parcel Deduplication & Modeled vs Observed Distinction

- **Parcel deduplication (`LOC_ID`)**: Summing `totalVal` across all 3,282 buildings without deduplication yields `$13,377,303,980`, whereas deduplicating `totalVal` by unique `locId` (`2,087` unique parcels) matches `asset_exposure.json` `totalPropValUsd = $5,940,321,310`.
- **Modeled exposure vs observed flooding**: `asset_exposure.json` and `exposure_benchmarks.csv` reflect modeled terrain-water reach at building ground centroids (`minReach >= groundNavd88Ft`), **not** observed flood depths, surveyed finished-floor elevations, or actual dollar losses.
- **Synthetic storm exercise**: `src/sim/stormExercise.ts` (`4.00` to `13.50 ft NAVD88` over 6 hours) is explicitly labeled non-observational and simulated.

## Old-to-New ID Mapping (V2 Handoff)

| Legacy MacMillan Asset / Source | Catalog ID | Edition |
| --- | --- | --- |
| `public/data/flood/{dem,reach_baseline,compound_pits}_{town,core}.bin` | `flood.reach` | `2026-12-14.1` |
| `public/data/flood/scenarios/*.bin`, `src/sim/stormExercise.ts` | `flood.scenarios` | `2026-12-14.1` |
| `public/data/flood/asset_exposure.json` | `flood.exposure` | `2026-12-14.1` |
| `public/data/flood/fema_zones.json`, `mcfrm_{2030,2050,2070}_{town,core}.bin` | `flood.reference` | `2026-12-14.1` |

## Gaps Reported to `#2`

- `wind-and-tide` (`#7`) uses `5.28 ft` MLLW-to-NAVD88 offset and packages copies of the `core` and `town` grids (`demo.wind-field` / `demo.extra-water`); `#36` must reconcile the `4.95 ft` (MLW) vs `5.28 ft` (MLLW) offset usage.
