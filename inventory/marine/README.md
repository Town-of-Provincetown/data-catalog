# `marine` (`#25`) — MacMillan Marine Operations Survey

- **Target repository**: `Town-of-Provincetown/macmillan`
- **Inspected revisions**: `origin/prod` `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0` (`origin/main` `501ac42a85657de0b0e541d6511b099fa470f9f4` updates UI/test runners only; `pipeline/build_marine_layers.py`, `src/sim/marineOps.ts`, and `public/data/marine/` are identical)
- **Key source files**: `pipeline/build_marine_layers.py`, `src/sim/marineOps.ts`, `public/data/marine/manifest.json`, `public/data/marine/navigation.json`, `public/data/marine/eelgrass.json`

## Owned Products

| Catalog ID | Edition | Role / Dist | Consumers | Upstream Source |
| --- | --- | --- | --- | --- |
| `marine.harbor-depth` | `2026-12-14.1` | `derived` / `reference` | `marine`, `pack` | `terrain.topobathy` (`core_fused_3ft` + `horizon_cudem_50ft`) |
| `marine.navigation` | `2026-12-14.1` | `derived` / `file` (`nav_aids.geojson`) | `marine`, `pack` | USCG Light List Vol. 1 + `property.landmarks` + `coast.structures` |
| `coast.eelgrass-state` | `2026-12-14.1` | `service` / `service` | `marine`, `pack` | MassDEP `Eelgrass_Pub3/FeatureServer/0` |

## Cross-Survey Links (`reads`)

- `terrain.bathymetry-survey` (`bathy` `#14`): linked in `dependencies.json:reads` (kept out of `record.parents` due to cross-datum/candidate status rule).
- `coast.eelgrass-survey` (`habitat` `#16`): linked in `dependencies.json:reads` to keep local CCS eelgrass survey lines distinct from state MassDEP `coast.eelgrass-state` polygons.
- `property.landmarks` (`built` `#23`): lighthouse positions (`long_point_light`, `wood_end_light`, `race_point_light`).
- `infrastructure.pier` (`pier` `#28`): MacMillan Pier berth/finger geometry for fairway spline endpoints (`boston_ferry`, `trawler_north`, `trawler_south`).
- `water.observed`, `water.astronomical`, `water.station-pvhm3` (`water` `#6`): NOAA `8446121` / NWPS `PVHM3` water levels driving dynamic tide coupling.

## Harbor Depth Grid, Tide Coupling, Draft & Wave Assumptions

- **Grid (`harbor_bathy.bin`)**: `256x256` little-endian `int16`, `scale = 0.02 ft`, `offset = 0.0`, `nodata = -32768`, `131,072` bytes (`0` nodata cells).
  - Domain: `X in [-10000, +8000] ft`, `Z in [-4000, +14000] ft` (`dx = dz = 70.3125 ft`), cell centers `x(col) = -10000 + (col + 0.5) * 70.3125`, `z(row) = -4000 + (row + 0.5) * 70.3125`.
  - Range: `[-155.22, +96.40] ft NAVD88`.
- **Tide Coupling & Draft / UKC Convention**:
  - `waterDepthFt = waterLevelNAVD88 - seabedNavd88Ft`
  - `ukcFt = waterDepthFt - draftFt - 0.5 * waveHsFt`
  - MLLW display conversion in `src/core/coords.ts` uses local assumption `elev_MLLW = elev_NAVD88 + NAVD88_IN_MLW (4.95) + 0.33 = elev_NAVD88 + 5.28 ft`.
- **Wave Exposure Model (`marineOps.ts`)**:
  - Uses wind presets (`sw20`, `se28`, `ne30`) or live wind inputs (`dirDeg` meteorological wind-from), shallow-water SMB fetch + breakwater shelter approximation; **not** a calibrated spectral SWAN/WAVEWATCH model and **not** measured harbor buoy waves.
- **Navigation & Eelgrass Distinction**:
  - `nav_aids.geojson` exports only the `10` reference USCG Light List Aids to Navigation (buoys verified `<= -14.0 ft NAVD88`).
  - The `104` mooring spots and `5` fairway splines in `navigation.json` are planning/illustrative layers, strictly non-navigational and distinct from operational harbor mooring permits (`mooring` `#17`, `inventory` `#34`).
  - `coast.eelgrass-state` (MassDEP FeatureServer/0, `4` harbor polygons = `592.85 acres`) is kept distinct from local CCS survey lines (`coast.eelgrass-survey`).

## Old-to-New ID Mapping (V2 Handoff)

| Legacy MacMillan Asset / Source | Catalog ID | Edition |
| --- | --- | --- |
| `public/data/marine/harbor_bathy.bin`, `marine/manifest.json` | `marine.harbor-depth` | `2026-12-14.1` |
| `public/data/marine/navigation.json` | `marine.navigation` | `2026-12-14.1` |
| `public/data/marine/eelgrass.json` (`Eelgrass_Pub3/FeatureServer/0`) | `coast.eelgrass-state` | `2026-12-14.1` |

## Gaps Reported to `#2`

- `navigation.json` mixes reference USCG Light List buoys/lights with procedurally placed illustrative mooring spots (`104` points); V2 should fetch verified operational mooring fields from PierKeeper (`inventory` `#34`) / mooring designs (`mooring` `#17`) separately from reference aids.
