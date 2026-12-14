# V1 Edition Reconciliation & Dependency Verification (`#36`)

- **Milestone**: Milestone 1 — Issue `#36` (*Resolve competing source editions and verify every dependency*)
- **Baseline date**: `2026-12-14`
- **Canonical V1 edition**: `2026-12-14.1`
- **Machine-readable companions**:
  - [`registry/relationships/graph.json`](../../registry/relationships/graph.json) — complete directed graph across all `80` catalog records (`79` logical IDs), `30` consumer manifests (`137` `reads` edges), `57` `record.parents` edges, `1` `supersedes` edge, and `23` cross-datum / cross-unit / cross-survey lineage edges.
  - [`registry/relationships/editions.json`](../../registry/relationships/editions.json) — canonical edition choices, overlapping-pair resolutions, quarantine/exclusion register (`11` `candidate` + `2` `excluded` records; `9` excluded GIS register rows), `7` `needs-owner-input` items, and minor cross-survey contributor routing items.
  - [`registry/relationships/test_relationships.py`](../../registry/relationships/test_relationships.py) — deterministic relationship and privacy verification suite.

---

## Executive Summary

| Verification Gate | Verified Count | Status |
| --- | ---: | --- |
| Catalog records (`products/*/records/*/*.json`) | 80 across 79 IDs (`67` `approved`, `11` `candidate`, `2` `excluded`) | Pass (`0` duplicate editions, `0` conflicting owners, `1` `supersedes` edge) |
| Consumer manifests (`inventory/*/dependencies.json`) | 30 | Pass (`0` orphaned `reads`, `0` missing `consumers` bindings) |
| Coverage keys (`#2`, `inventory/coverage/keys.json`) | 30 | Pass (`missing: []`, `unexpected: []`) |
| Staff GIS register rows (`#3`, `gis-reg-01`..`gis-reg-33`) | 33 (`24` `candidate`, `9` `excluded`) | Pass (`0` missing rows; `gis-reg-13` quarantined as `property.structures-2025`) |
| Direct `record.parents` edges | 57 | Pass (acyclic, vertical-datum & approval compatible) |
| Cross-datum / cross-unit / cross-survey lineage edges | 23 | Documented in `registry/relationships/graph.json` |
| `PRIVATE` heuristic & size/UTF-8 check | 100% | Pass across `products/`, `inventory/`, `registry/`, `reports/` |

---

## Overlapping Source & Edition Reconciliations

### 1. `#6` (`water`) <-> `#26` (`weather`): NOAA `PVHM3` / `8446121`, Time Zones, and Feed Separation

- **Canonical ownership**:
  - `water` (`#6`) is the sole owner of `water.observed`, `water.forecast`, `water.astronomical`, and `water.station-pvhm3`.
  - `weather` (`#26`) reuses all four `water.*` editions via `inventory/weather/dependencies.json:reads` and owns `wind.observed` (NWS `KPVC` METAR), `wind.model` (Open-Meteo atmospheric), `water.waves` (Open-Meteo marine), and `weather.current` (composite orchestration interface, `status: "candidate"`, `distribution.kind: "metadata"`).
- **Station & datum reconciliation**:
  - Live HTTPS verification (`2026-12-14T18:41:35Z`) confirmed NWPS `PVHM3` (`42.0497, -70.1822`, `MLLW` `1983-2001` NTDE, flood stages `11.5`/`13.0`/`14.0`/`15.0` ft MLLW) and CO-OPS `8446121` (`MLLW = 4.02`, `MLW = 4.35`, `MSL = 9.05`, `MHW = 13.64`, `MHHW = 14.10` ft on station datum).
  - **Vertical datum offset**: NWPS `PVHM3` reports **`5.462` ft** (`NAVD88` surface offset above `MLLW`), whereas MacMillan `src/env/environment.ts` uses `mllwVal + mlwOffset - 4.95` (equivalent to `5.28` ft). The `4.95` ft (`MLW`) and `5.28` ft (`MLLW`) constants are quarantined as local assumptions and superseded by `5.462` ft in `water.station-pvhm3`.
- **Time & source separation**:
  - All catalog timestamps (`observed_at`, `issued_at`, `valid_to`, `retrieved_at`, `checked_at`) are stored in **UTC (`Z`)**. User-facing displays (`tools/water-level/index.html`, `macmillan/src/env/environment.ts`) convert to **`America/New_York`** (`EST -05:00` / `EDT -04:00`) with explicit DST handling (23-hour spring-forward and 25-hour fall-back days).
  - Station observations (`PVHM3`, `KPVC`; `observationTime` expiry `60` min / `90` min with `-5` min future skew), modeled forecasts (`Open-Meteo` hourly/15-min `unixtime`), and illustrative fallbacks (`DEFAULT_WIND_BY_WEATHER`: `6`/`9`/`12`/`5`/`18`/`14` kt) are strictly separated and never presented as live measurements. Note `macmillan@origin/prod` (`ce8cd11`) retains `observations.ts` expiry gates and `timeformat=unixtime` that were removed on `origin/main` (`501ac42`); `origin/prod` is the V1 baseline.

### 2. `#13` (`parcels`) <-> `#23` (`built`): Town 2025 vs. MassGIS M242 FY26, `LOC_ID`, Missing `structures25`, and Footprints

- **Competing parcel editions reconciled**:
  - **Town 2025 (`gis-reg-12`, `parcels20.shp`)**: `2,383` polygons in **`EPSG:2249`** (`US survey foot`), `2,372` unique non-blank `LOC_ID`s, `11` blank `LOC_ID`s, `2,367` unique `ADDRESS` strings (`5` duplicate addresses), zero personal owner/valuation columns. An identical SHA-256 copy exists in the Chapter 91 folder (`gis-reg-30`, linked via `access` `reads` without re-publication).
  - **MassGIS L3 FY26 (`gis-reg-09`, `M242`)**: `2,418` `TaxPar` polygons (`FEE=2,369`, `WATER=25`, `PRIV_ROW=20`, `TAX=3`, `ROW=1`), `190` `OthLeg`, `0` `Misc`, and `4,984` `M242Assess` rows across `2,371` unique `LOC_ID`s (`569` multi-account condo/parcel groups up to `84` accounts on one `LOC_ID`). **CRS discrepancy resolved**: the staff register listed `EPSG:2249`, whereas live `.prj` sidecars verify **`EPSG:26986`** (`NAD83 / Massachusetts Mainland`, `metre`).
  - **Cross-source `LOC_ID` overlap**: `2,357` `LOC_ID`s appear in both `parcels20.shp` and `M242TaxPar`, `15` only in `parcels20`, and `61` only in `M242TaxPar`. Working WGS84 shapefile and MassGIS FY26 KMZ exports (`gis-reg-20`, `28`, `29`) retain owner/mailing columns and are quarantined under `property.parcel-exports` (`status: "candidate"`, `distribution.kind: "metadata"`).
- **Missing `structures25` (`gis-reg-13`)**:
  - Town GIS offered `structures25` on `2026-12-01` and declined acquisition on `2026-12-02`. Read-only holdings sweep confirms **`0` structure files** in Town source holdings.
  - Explicitly quarantined as `property.structures-2025` (`status: "excluded"`, `distribution.kind: "metadata"`).
- **Building footprints & `LOC_ID` join (`built` `#23`)**:
  - `property.buildings` derives from MassGIS `Building_Structures` (`TOWN_ID=242`): **`3,300` raw footprints** minus `7` MacMillan Pier hero-mask structures (`infrastructure.pier`) minus `11` hero landmarks (`property.landmarks`) = **`3,282` bundled footprints** (`west_end`: 1,269, `center`: 880, `east_end`: 514, `upland`: 496, `seashore`: 123).
  - **`LOC_ID` join semantics**: `3,231` of `3,282` footprints (`98.45%`) match MassGIS parcels across `2,087` unique `locId` keys (`656` shared by multiple structures; `51` unmatched). Joins **must** key on `LOC_ID` (never street address alone), deduplicate parcel `totalVal` by `LOC_ID` (confirming `$5,940,321,310` deduplicated vs `$13,377,303,980` naive sum), and restrict attributes to the public allowlist.

### 3. `#14` (`bathy`) <-> `#22` (`terrain`) <-> `#24` (`flood`) <-> `#25` (`marine`): CCS 50 cm Pair, USGS/CUDEM, `M_TO_FT`, and `NAVD88` vs. `MLLW`

- **Same-name bathymetry pair (`gis-reg-02` vs. `gis-reg-15`)**:
  - `terrain.bathymetry-survey` (`gis-reg-02`, CCS 2025 source): `4608 x 4864` Float32 GeoTIFF, `EPSG:6348`, `0.5 m` cells, `NAVD88` metres (positive up), `1` TIFF IFD + external `30,938,677`-byte `.ovr`, **`89,712,367` bytes** (`SHA-256` prefix `8cd939c52e82bfda`, Band 1 checksum `16770`, mtime `2025-11-19T18:09:46Z`).
  - `terrain.bathymetry-edited` (`gis-reg-15`, working copy rewritten `2026-04-13T16:00:53Z`): **`120,650,393` bytes** (`SHA-256` prefix `e04963d74a41ad63`), **8 internal TIFF IFDs** (full-res + **7 internal pyramid overviews** down to `36 x 38`).
  - **Read-only pixel comparison (`inventory/bathy/comparison.json`)**: Across all `22,413,312` cells (`9,794,977` valid, `12,618,335` nodata `-99999.0`), there are **`0` mask differences and `0` nonzero pixel deltas** (bit-for-bit identical Band 1 float32 values, identical Band 1 checksum `16770`, min `-19.0796 m`, max `-0.1886 m`).
  - **Resolution**: Both remain `candidate` (`metadata`) with `needs-owner-input` pending steward decision to retire/deduplicate the working copy or adopt the internally tiled file. MacMillan (`terrain` `#22`, `marine` `#25`) and PierKeeper (`surveys` `#33`) reference `terrain.bathymetry-survey`; QGIS (`qgis` `#20`) binds `terrain.bathymetry-edited`.
- **USGS 3DEP / NOAA CUDEM fusion & `M_TO_FT` vs. US survey foot**:
  - `terrain.topobathy` fuses NOAA CUDEM 2021v1 (`1/9` & `1/3` arcsec, `EPSG:4269`), USGS 3DEP 1m (`MA_CentralEastern_2021_B21`, `EPSG:26919`, hydro-flattened ocean pixels cleared), and the CCS pier crop (`X[-350,1750] Z[-850,1350]`) into `EPSG:2249` (`NAVD88` ft) LOD0/1/2 tiles and `water_depth_grid.bin` (which stores **seabed elevation in ft NAVD88**, not water depth).
  - **`M_TO_FT` discrepancy**: `build_terrain.py` and `build_flood_layers.py` use international foot `M_TO_FT = 3.280839895` (`1 / 0.3048`) on vertical elevations (`~2.0 ppm` = `~0.0002 ft` at 100 ft), while delegating horizontal warping to `gdalwarp -t_srs EPSG:2249` (`US survey foot = 1200/3937 m`, `3937/1200 = 3.280833333...`). Applying `3.280839895` horizontally would shift Provincetown coordinates by `~6.043 ft` and is prohibited by `#5`.
- **`NAVD88` vs. `MLLW` (`4.95` vs. `5.28` vs. `5.462` ft) & cross-datum `parents` rule**:
  - `NAVD88_IN_MLW = 4.95` ft (`terrain.topobathy`, `marine.harbor-depth`) and `5.28` ft (`4.95 + 0.33` `MLLW_OFFSET_FROM_MLW` in `coords.ts`, `wind-and-tide`, `harbor.replay`) are quarantined local assumptions vs. NOAA NWPS `PVHM3` **`5.462` ft** (`NAVD88` above `MLLW`).
  - Because `scripts/catalog/checks.py:geospatial()` forbids `record.parents` edges between differing `(datum, epoch, units, positive)` tuples, cross-datum lineage (`terrain.bathymetry-survey` `NAVD88 m` -> `terrain.topobathy` `NAVD88 ft` -> `survey.depth-tile` `MLLW m down`, and `water.*` `MLLW ft` -> `marine.*`/`harbor.replay` `NAVD88 ft`) is represented explicitly in `registry/relationships/graph.json["edges"]["cross_datum_and_lineage_edges"]` and `inventory/*/dependencies.json:reads`.

### 4. `#7` (`wind`) <-> `#30` (`pack`) <-> `#23`/`#24`: Compressed Offline Bundle vs. Canonical MacMillan Products

- **Canonical sources**: `built` (`#23`) owns `property.buildings` (`3,282` footprints) and `infrastructure.roads` (`785` segments); `flood` (`#24`) owns `flood.reach` (`512x384` Int16 `0.02` ft `NAVD88` grids at `62.5` ft `town` and `31.25` ft `core` spacing).
- **MacMillan `pack` (`#30`)**: Owns `views.waterfront` (`reference`) and `views.meeting-pack` (`file`, `125` data files totaling `10,521,849` bytes, `origin/prod` digest `__PUBLIC_DATASET__ = b18a6ab4c4eb`, `meeting-sw.js` Cache Storage verifier). Note: upstream `macmillan` `meetingLayers()` currently bundles raw `pier/macmillan_pier.json` and `infra_*.geojson`; V2 (`#66`/`#68`) will swap to cleared public editions (`infrastructure.pier`) while keeping `infrastructure.asset-registry` restricted.
- **`wind` (`#7`)**: `tools/wind-and-tide/index.html` (`tools@bc2b439`) embeds a static `2026-12-06` gzip+base64 payload (`1,069,560` base64 chars) unpacked from those exact `3,282` footprints, `785` roads, and `512x384` `core`/`town` reach grids, paired with synthetic simulations (`demo.wind-field`, `demo.tide-surge`, `demo.extra-water`, all `synthetic: true`). It applies the quarantined `+5.28` ft NAVD88->MLLW offset (`5.28 + 0.02 * grid`) and remains strictly a downstream offline demonstration consumer of `#23`/`#24`.

### 5. `#9` (`lean`) <-> `#10` (`lex`): Four Town PDFs, Checksums, and `law.state-mgl-c90b` ID Audit

- **Single source ownership (`lean` `#9`)**: `lean` owns `law.source-editions` and the four municipal PDF source records (`law.bylaws-general`, `law.bylaws-zoning`, `law.regs-harbor`, `law.regs-parking`), plus state/pilot records (`law.state-322cmr6`, `law.recreation`, `law.state-mgl-c40-21d`, `law.state-mgl-c90b`) and `demo.shellfish-cases` (`synthetic: true`).
- **Cross-repo checksum & page-count parity (`lex` `#10`)**: All four town PDFs match byte-for-byte across `tools/lex-lean/regulations_source/SHA256SUMS`, `lex@origin/design/structure-mode` (`6dcd97d`), and `lex@origin/gh-pages:Lex.html` (`4ec9e3e`):
  - `law.bylaws-general` (`g`, `2026-10-05`, `102` pp, `1,274` IDs, `31` aliases): `29f8de9892c7fd74345a72adaa50a92ab049eba421e759b819f2ffda418423f2` (byte-identical to `lex-lean/sources/Bylaws.pdf`).
  - `law.bylaws-zoning` (`z`, `2026-06-30`, `138` pp, `1,821` IDs, `24` aliases): `2951ba5cc166c937a8ba69e70d8a578f6e3257b1a1e165bd49a23bd7857e14a5`.
  - `law.regs-harbor` (`h`, `2022-05-09`, `55` pp, `604` IDs, `13` aliases): `c7ddc09618c10a1f75d1f8e6cac261c4be701e9d91d14dcec920358b74857c64`.
  - `law.regs-parking` (`p`, `2026-11-09`, `58` pp, `1,099` IDs, `4` aliases): `d3f1302c7392730492d50ca03f9b0ef5558c345c8dd7963f63d1462db2d82408`.
  - Cover revision dates remain explicitly separated from unverified legal effective dates (`null`), and all source PDFs remain `reference` records pending municipal PDF redistribution clearance.
- **ID vs. statutory content reconciliation (`law.state-mgl-c90b`)**:
  - The V1 shared ID contract reserves `law.state-mgl-c90b`, whereas `tools/lex-lean/sources/Section52.txt` (`SHA-256: 0e2955fe5cb46bf6e1fc96fdadddca3de095803da7db5b814b0aae7ba1886b44`, `1,336` bytes) and `Pilot.lean` encode **MGL c. 130 s. 52** (municipal shellfish authority).
  - V1 retains the canonical `law.state-mgl-c90b` ID (so `#2`/`#9`/`SPEC.md` contracts stay intact) while `law.state-mgl-c90b/2026-12-14.1.json` records the true MGL c. 130 s. 52 citation and `malegislature.gov` URL; V2 owner confirmation is logged in `owner_input_items` (`oi-lean-mgl-id-naming`) to decide whether to rename the logical ID to `law.state-mgl-c130-52`.

### 6. `#16` (`habitat` / `chart.archive`) <-> `#31` (`chart`) / `#32` (`towns`) / `#25` (`marine`): Charts, Boundaries, and Eelgrass

- **NOAA 13249 KAP (`chart.archive`, `#16`) vs. ENC PMTiles (`basemap.nautical`, `#31`)**:
  - `chart.archive` is the static 2007 Edition 13 / 2010 NTM `13249_1.KAP` (`10961x9338`, `3,055,377` bytes, `MLLW` ft positive down) delivered inside the CCS 2025 QGIS package; it is quarantined (`status: "candidate"`, `distribution.kind: "metadata"`) and strictly non-navigational.
  - `basemap.nautical` builds `protomaps-new-england.pmtiles` and `shoals-new-england.pmtiles` (`DRVAL2 <= 5.5 m` from NOAA S-57 ENCs, `MLLW` m positive down; staging adds `noaa-enc-new-england.pmtiles` z10–z14), preserving `"NOAA ENC (not for navigation)"` attribution.
- **Census 500k (`boundaries.reference`, `#16`) vs. TIGER 2024 Municipal (`boundaries.municipal`, `#32`)**:
  - `boundaries.reference` catalogs US Census 2025 1:500k cartographic boundaries (`cb_2025_us_county_500k`, `cb_2025_us_cousub_500k`, `EPSG:4269`) and the NPS Cape Cod National Seashore boundary (`EPSG:26986`, `44,305.69` acres) for staff GIS workflows.
  - `boundaries.municipal` derives from US Census TIGER/Line 2024 New England county subdivisions (`1,603` features, `10 m` and `25 m` simplified `EPSG:4326` gzip GeoJSON, keyed by 10-digit `GEOID` to disambiguate `255` duplicate town names), plus `municipality.public-facts` (staging `authorityfacts`, `needs-owner-input` for production scope).
- **CCS Eelgrass Lines (`coast.eelgrass-survey`, `#16`) vs. MassDEP Polygons (`coast.eelgrass-state`, `#25`)**:
  - `coast.eelgrass-survey` (`gis-reg-03`) holds `9` local CCS 2025 `LineString` boundary segments in `EPSG:6348` (`candidate`, `metadata`), distinct from `coast.habitat` (`Northeast Ocean Data Habitat.gdb`, `7` regional layers) and `coast.eelgrass-state` (`MassDEP FeatureServer/0`, `4` statewide polygons = `592.85 acres` in `EPSG:26986`, `service`).

### 7. `#17` (`mooring`) <-> `#34` (`inventory`): Evidence & Planning Drafts vs. Operational References

- **Strict non-promotion boundary**:
  - `mooring` (`#17`) preserves the pre-redaction mooring evidence baseline as an excluded metadata-only edition (`harbor.mooring-evidence@2026-12-14.0`, `status: "excluded"`) explicitly superseded by `harbor.mooring-evidence@2026-12-14.1` (`synthetic: true`), alongside `harbor.field-design@2026-12-14.1` (`synthetic: true`), while excluding all 6 PII/external/unreviewed GIS rows (`gis-reg-16` Flyers GPS KMZ, `gis-reg-17` LynxLog CSV, `gis-reg-22` OnlineMooring export, `gis-reg-31` Mooring Truth `.qgz` with broken external `ptown_moorings_20251204.gpkg` shortcut, `gis-reg-32` draft parcelization with `holder` column, `gis-reg-33` external KML/KMZ/0-byte `Rental Mooring Fields.geojson`).
  - `inventory` (`#34`) cross-references `harbor.mooring-evidence` and `harbor.field-design` in `dependencies.json:reads` solely for lineage and publishes `harbor.places` and `harbor.asset-types` (`synthetic: true` vocabulary/hierarchy, keeping `prod` separate from `staging` `patons`, `mooring_inspections`, and `ObservedPositionOverlay`). Draft field geometries and unreviewed GPS points are never promoted into assigned moorings or permitted inventory units.

### 8. `#2` (`coverage`) <-> `#3` (`gis-register`) <-> All 30 Surveys: Quarantine & Cross-Survey Gap Audit

- **Quarantine & Exclusion Register (`11` `candidate` + `2` `excluded` catalog records; `9` excluded GIS rows)**:
  - All `11` `candidate` records (`chart.archive`, `coast.eelgrass-survey`, `infrastructure.asset-registry`, `operations.asset-status`, `property.parcel-exports`, `survey.harbor-delivery`, `survey.sidescan`, `survey.targets`, `terrain.bathymetry-edited`, `terrain.bathymetry-survey`, `weather.current`) and both `excluded` records (`property.structures-2025@2026-12-14.1`, `harbor.mooring-evidence@2026-12-14.0` superseded by `2026-12-14.1`) use `distribution.kind: "metadata"`.
  - Zero `approved` records have `distribution.kind == "metadata"` or any unapproved parent.
  - All `9` `excluded` rows in `inventory/gis-register/reconciliation.json` (`gis-reg-13`, `16`, `17`, `22`, `24`, `27`, `31`, `32`, `33`) are quarantined in `editions.json`.
- **Minor cross-survey gaps routed to owning issues (not edited by `#36`)**:
  1. **`qgis` (`#20`) <-> `world` (`#21`) — RESOLVED**: `projects.harbor` (`qgis_layer_dependencies.csv`) documents `16` active XYZ/WMS layers (`5` orthoimagery -> `imagery.aerial`, `11` satellite/Wayback -> `imagery.satellite`). Both `world` records now list `"qgis"` in `consumers` and `inventory/qgis/dependencies.json` now reads both `imagery.aerial` and `imagery.satellite` as remote tile services.
  2. **`qgis` (`#20`) <-> `parcels` (`#13`) / `bathy` (`#14`)**: `property.parcels`, `survey.harbor-delivery`, and `terrain.bathymetry-survey` list `"qgis"` in `consumers`, whereas `inventory/qgis/dependencies.json` omits them in `reads` (the active main QGZ binds `terrain.bathymetry-edited` rather than `terrain.bathymetry-survey` and does not directly load `parcels20`).
  3. **`world` (`#21`) <-> `chart` (`#31`) / `terrain` (`#22`) / `pack` (`#30`) — `pack` RESOLVED**: `pack (#30)` <-> `imagery.satellite (#21)` is now resolved (`meeting_pack_assets.csv` reclassified 23 NASA Blue Marble files to `imagery.satellite` and `inventory/pack/dependencies.json` now reads `imagery.satellite`). Remaining minor gap: `imagery.aerial` lists `"chart"` and `imagery.satellite` lists `"terrain"` in `consumers`, whereas `chart` reads only `imagery.satellite` and `terrain` reads only `imagery.aerial`.
  4. **`embeds` (`#12`) <-> `pack` (`#30`)**: `views.meeting-pack` lists `"embeds"` in `consumers`, whereas `inventory/embeds/dependencies.json` reads `views.waterfront` and `views.harbor`.
  5. **`surveys` (`#33`) <-> `sonar` (`#15`)**: `survey.targets` lists `"surveys"` in `consumers`, whereas `inventory/surveys/dependencies.json` reads `terrain.bathymetry-survey` and `survey.sidescan`.
  6. **`terrain` (`#22`) <-> `bathy` (`#14`)**: `terrain.bathymetry-edited` lists `"terrain"` in `consumers`, whereas `inventory/terrain/dependencies.json` intentionally reads `terrain.bathymetry-survey`.
  7. **`marine` (`#25`) <-> `habitat` (`#16`)**: `coast.habitat` lists `"marine"` in `consumers`, whereas `inventory/marine/dependencies.json` reads `coast.eelgrass-survey`.
  8. **Group `consumers` arrays (`terrain`, `built`, `flood`, `weather`)**: `22` per-record `consumers` entries follow the uniform survey-group lists from `SPEC.md` Section 5 (e.g., `environment.canopy` -> `wind`/`flood`/`marine`) even where downstream `dependencies.json` manifests only `read` the specific records each pipeline uses.

---

## Steward `needs-owner-input` Register

1. **`#14` (`bathy`)**: Confirm whether to retire/deduplicate `terrain.bathymetry-edited` (`2026-04-13`, 8 IFDs) or designate it canonical, and clear public raster tile packaging.
2. **`#17` (`mooring`)**: Resolve broken external `ptown_moorings_20251204.gpkg` shortcut (`gis-reg-31`), 0-byte `Rental Mooring Fields.geojson` (`gis-reg-33`), and `to-review` imports (`gis-reg-22`, `33`).
3. **`#19` (`access`)**: Confirm Chapter 91 case-note restrictions and redaction plan for Shared Shoreline `1127_geocoded_final.gpkg`.
4. **`#20` (`qgis`)**: Re-point 3 retired QField-copy layer bindings (`survey.targets` x2, `coast.eelgrass-survey`) and remove/replace ephemeral `hand_points` layer in the main QGZ.
5. **`#28` / `#29` (`pier` / `relay`)**: Confirm Town Marine/DPW security clearance for utility asset coordinates (`infrastructure.asset-registry`) and relay endpoint policy (`operations.asset-status`), and align MacMillan `meetingLayers()` in V2.
6. **`#32` (`towns`)**: Confirm staging `authorityfacts` scope promotion to production (`municipality.public-facts`).
7. **`#9` / `#36` (`lean`)**: Confirm whether V2 renames `law.state-mgl-c90b` to `law.state-mgl-c130-52` to match `Section52.txt` (MGL c. 130 s. 52).
