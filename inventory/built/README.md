# `built` (`#23`) — MacMillan Buildings, Roads, Landmarks, and Canopy Survey

- **Target repository**: `Town-of-Provincetown/macmillan`
- **Inspected revisions**: `origin/prod` `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0` (`origin/main` `501ac42a85657de0b0e541d6511b099fa470f9f4` differs only in minor UI/test wiring; `pipeline/build_buildings_roads.py` and `public/data/{buildings,roads,canopy}/` are identical)
- **Key source files**: `pipeline/build_buildings_roads.py`, `src/town/buildings.ts`, `src/town/roadsAndCanopy.ts`, `src/town/landmarks.ts`, `src/ui/search.ts`, `public/data/buildings/manifest.json`, `public/data/canopy/manifest.json`

## Owned Products

| Catalog ID | Edition | Role / Dist | Consumers | Upstream Source |
| --- | --- | --- | --- | --- |
| `property.buildings` | `2026-12-14.1` | `derived` / `file` (`buildings_sample.geojson`) | `built`, `flood`, `marine`, `pack`, `wind` | MassGIS `Building_Structures` + `Massachusetts_Property_Tax_Parcels` (`TOWN_ID=242`) + `terrain.elevation` |
| `property.landmarks` | `2026-12-14.1` | `derived` / `file` (`landmarks.geojson`) | `built`, `flood`, `marine`, `pack`, `wind` | 11 OSM/MassGIS hero landmarks + `terrain.elevation` |
| `infrastructure.roads` | `2026-12-14.1` | `derived` / `reference` | `built`, `flood`, `marine`, `pack`, `wind` | MassDOT `MassDOTRoads_gdb` (`CITY=242`) + OSM bike trails & KPVC runway |
| `environment.canopy` | `2026-12-14.1` | `derived` / `reference` | `built`, `flood`, `marine`, `pack`, `wind` | MassGIS 2023 z16 orthos ExG mask + OSM landcover + `terrain.elevation` |

## Reconciliation: 3,300 Raw -> 3,282 Bundled Structures

- **Raw MassGIS `Building_Structures` (`TOWN_ID=242`)**: `3,300` footprints.
- **Excluded — MacMillan Pier Hero Mask (`7` structures)**: `pierS in [0.0, 1350.0]`, `eastOffset in [-135.0, 400.0]` (`308864_867595`, `308875_867590`, `308884_867583`, `308895_867575`, `308909_867574`, `309056_867461`, `309094_867443`), modeled in detail by `infrastructure.pier`.
- **Excluded — Hero Landmarks (`11` structures)**: `304026_868758`, `305887_870619`, `306180_870322`, `307544_867793`, `308137_867385`, `308206_864255`, `308301_866889`, `308548_867703`, `308638_867600`, `308897_867853`, `310240_865610`, modeled in `property.landmarks`.
- **Bundled Baseline Total**: `3,300 - 7 - 11 = 3,282` (`west_end`: 1,269, `center`: 880, `east_end`: 514, `upland`: 496, `seashore`: 123).

## `LOC_ID` Parcel Join Semantics & Public Attribute Allowlist

- **Join coverage**: `3,231` of `3,282` bundled structures (`98.45%`) join to MassGIS standardized parcels (`2,087` unique `locId` values); `51` structures have `locId: null` (e.g., `308302_866766`).
- **Shared parcels & condos**: `656` `locId` keys are shared by multiple buildings (up to 26 structures on `M_311915_868911`). Condo units sharing a `LOC_ID` are aggregated in `aggregate_parcels()` using `max(TOTAL_VAL)` and `sum(BLDG_VAL)`. Downstream exposure sums **must** deduplicate `totalVal` by `locId`.
- **Public attribute allowlist**: Only `id`, `neighborhood`, `loc_id`, `addr`, `use_code`, `use_desc`, `zoning`, `year_built`, `stories`, `style`, `bldg_val`, `total_val`, `ground_navd88_ft`, `ground_min_ft`, `eave_ft`, `ridge_ft`, `roof_type`, `area_sq_ft` are published. Personal/private assessor columns (owner names, mailing addresses, personal contact identifiers) are strictly excluded.

## Roads, Canopy Units, and Landmark Search

- **Roads (`roads.json`)**: `785` segments (`61.38 mi`: `local=453`, `arterial=159`, `commercial=79`, `route6=38`, `trail=49`, `runway=7`). Preserves `oneway: true/false` street directionality (e.g., Commercial St, Race Point Rd).
- **Canopy (`trees.bin`)**: `7,767` records, `int16` little-endian, `strideBytes = 10` (`x`, `y_navd88`, `z`, `height_ft`, `species_code`). Units are **integer feet NAVD88 (`scale = 1.0`, range `[6, 91]`)** and **feet (`[10, 46]`)** for height; species codes `0..3` are procedural proxies.
- **Search (`search_index.json`)**: `2,086` entries (`11` `lm:<id>` landmarks + `2,075` deduplicated parcel/address keys), searchable by fuzzy subsequence in `src/ui/search.ts` alongside 12 `QUICK_JUMP_DESTINATIONS`.

## Old-to-New ID Mapping (V2 Handoff)

| Legacy MacMillan Asset / Source | Catalog ID | Edition |
| --- | --- | --- |
| `public/data/buildings/{west_end,center,east_end,upland,seashore}.json`, `buildings/manifest.json` | `property.buildings` | `2026-12-14.1` |
| `public/data/buildings/landmarks.json`, `search_index.json` | `property.landmarks` | `2026-12-14.1` |
| `public/data/roads/roads.json` | `infrastructure.roads` | `2026-12-14.1` |
| `public/data/canopy/trees.bin`, `canopy/manifest.json` | `environment.canopy` | `2026-12-14.1` |

## Gaps Reported to `#2`

- As noted in `#3` and `#13`, `structures25` is not in the Town GIS library; MacMillan pulls MassGIS `Building_Structures` live at build time.
- Roof shapes/heights and tree canopy placements are procedural derivatives; V2 should preserve explicit model-vs-survey attribution in property inspectors.
