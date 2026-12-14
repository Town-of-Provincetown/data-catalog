# MacMillan Harbor History & Shoreline (`replay`, #27)

- **Inspected revisions**:
  - `Town-of-Provincetown/macmillan@origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `pipeline/fetch_replay.sh`, `pipeline/build_replay.mjs`, `public/data/replay/{manifest,shore,2024-07-15,2024-12-21}.json`, `src/sim/{daySamples,harborReplay,playbackClock}.ts`, `src/ui/shoreline.ts`, `docs/harbor-history.md`, `scripts/verify_replay.mjs`
  - `Town-of-Provincetown/macmillan@origin/main` (`501ac42a85657de0b0e541d6511b099fa470f9f4`): `src/sim/harborReplay.ts` (note: `origin/main` lacks `daySamples.ts`, `regularDay()` DST rejection, and `conditions()` gap handling present on `origin/prod`)

## Upstream Reads & Owned Products

| Catalog ID | Edition | Role / Kind | Description |
| --- | --- | --- | --- |
| `water.astronomical` | `2026-12-14.1` | `service` (read from `#6`) | NOAA CO-OPS `8446121` 6-minute MLLW harmonic tide predictions |
| `wind.observed` | `2026-12-14.1` | `service` (read from `#26`) | KPVC METAR wind/sky semantics (historical archive retrieved via IEM ASOS) |
| `coast.shoreline` | `2026-12-14.1` | `file` (owned) | MassCZM / USGS Long Point high-water shorelines (1933, 1994, 2018) in `data/long_point_shoreline.geojson` |
| `harbor.replay` | `2026-12-14.1` | `file` (owned) | Deterministic 24-hour harbor replay fixture (`2024-07-15` EDT, `2024-12-21` EST) in `data/harbor_replay_days.csv` |

## Field Mapping & Units

### 1. `coast.shoreline` (`data/long_point_shoreline.geojson`)
- **Upstream**: Massachusetts CZM / USGS Shoreline Change Project 2018 Update (`MA_Shoreline_Change_Project__2018_Update__WFL1/FeatureServer/12`, objectIds `66, 67, 124, 130, 182, 187`, `outSR=2249`).
- **Crop & precision**: `build_replay.mjs` clips to Town World `[1800 <= X <= 5600, 5300 <= Z <= 9000]` ft (`0.1 ft` rounding), preserving gaps between disconnected segments (`11` total `LineString` segments across `1933`, `1994`, `2018`); catalog artifact reprojects Town World `EPSG:2249` back to `EPSG:4326` WGS84 for GeoJSON interchange.
- **Limitations**: 1933/1994 high-water marks and 2018 lidar MHW use different shoreline indicators; planning/educational comparison only (do not infer erosion rates or legal boundaries).

### 2. `harbor.replay` (`data/harbor_replay_days.csv`)
- **Dates**: `2024-07-15` (`startUTC = 2024-07-15T04:00:00Z`, EDT) and `2024-12-21` (`startUTC = 2024-12-21T05:00:00Z`, EST). Both span midnight-to-midnight (86,400 s) in `America/New_York`. DST transition days (`2024-03-10` 23h, `2024-11-03` 25h) are rejected by `regularDay()`.
- **Tide predictions**: `241` points per day (`second_offset = 0..86400` step `360 s`, i.e., 6 minutes). Converted from NOAA CO-OPS 8446121 MLLW (`ft`) to NAVD88 (`ft`) via `tide_navd88_ft = tide_mllw_ft - 5.28` (`NAVD88_IN_MLW = 4.95` + `MLLW_OFFSET_FROM_MLW = 0.33`). Start, noon, and next midnight check values: `1.809, 2.235, 2.742` ft MLLW (`2024-07-15`); `3.354, 3.711, 2.221` ft MLLW (`2024-12-21`).
- **Weather observations**: `25` KPVC ASOS reports per day via Iowa Environmental Mesonet (`second_offset = i*3600 - 240`, i.e., `:56` past each hour). Reports are held for `< 3600 s` only (`conditions()` leaves a gap rather than extrapolating past 1 hour). On `2024-07-15` at `second_offset = 64560` (`21:56:00Z`), `wind_dir_deg` is missing (`""`/`null`) and UI explicitly displays an illustrative north wind notice.
