# Consumer Census & Coverage Ledger

This document satisfies [Milestone 1 issue #2](https://github.com/Town-of-Provincetown/data-catalog/issues/2) by reconciling [docs/inventory.md](inventory.md) against all six `Town-of-Provincetown` GitHub repositories, live GitHub Pages and Railway deployments, unlinked sub-routes, generated artifacts, archives, and read-only staff GIS holdings.

Machine-readable companions:
- [`inventory/coverage/keys.json`](../inventory/coverage/keys.json) — authoritative array of the **30** in-scope V1 consumer survey keys consumed by `scripts/catalog/data.py`.
- [`inventory/coverage/ledger.json`](../inventory/coverage/ledger.json) — structured ledger of repository revisions, deployments, consumer mappings, and explicit dispositions.

---

## Executive Summary

- **Repositories inspected:** 6 (`tools`, `macmillan`, `pierkeeper`, `lex`, `design-system`, `data-catalog`).
- **Active public/service deployments:** 4 GitHub Pages sites (`tools`, `macmillan`, `lex`, `design-system`) and 3 Railway services (`pierkeeper.com` prod, `staging.pierkeeper.com` staging, `macmillan-production.up.railway.app` relay). `data-catalog` has no GitHub Pages site (`404`) and targets GitHub Release `v1.0.0`.
- **In-scope consumer keys:** **30** (`parcels`, `bathy`, `sonar`, `habitat`, `mooring`, `marina`, `access`, `qgis`, `water`, `wind`, `bid`, `lean`, `lex`, `design`, `embeds`, `world`, `terrain`, `built`, `flood`, `marine`, `weather`, `replay`, `pier`, `relay`, `pack`, `chart`, `towns`, `surveys`, `inventory`, `permits`).
- **Unmapped active consumers:** **0**. Every newly inspected branch, unlinked tool path (`wind-and-tide/`, `bid-manager/`, `lex-lean/`), link-only index (`tools/index.html`, `lex` `gh-pages` `index.html`), generated bundle (`lex/gh-pages/Lex.html`, `macmillan/public/data/**`), legacy prototype (`macmillan/build/`), pilot adapter (`macmillan/pilot/`), staging divergence, and supplementary GIS folder (`Chapter 91 Working Group`, `Moorings`, `Eelgrass`) resolves either to an existing V1/V2 survey pair or to an explicit retired/generated/meta disposition.

---

## Repository & Deployment Census

| Repository | Inspected Branch Revisions | Deployment / Pages Target | Key Divergences & Notes |
| --- | --- | --- | --- |
| `Town-of-Provincetown/tools` | `origin/prod` = `origin/main` = `bc2b4399f5ee4a7139dc5f29bbe0094745b412d3` | GitHub Pages (`main`, workflow): `https://town-of-provincetown.github.io/tools/` | Root `index.html` links only `water-level/`. `wind-and-tide/`, `bid-manager/`, and `lex-lean/` exist in the tree and Pages artifact without root navigation links. `.github/workflows/pages.yml` injects `WINDY_MAP_KEY` into `config.js`. Pre-merge branches (`wip`–`wip6`, `codex/lex-lean`, `setup-environment`) are superseded. |
| `Town-of-Provincetown/macmillan` | `origin/prod` = `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`; `origin/main` = `501ac42a85657de0b0e541d6511b099fa470f9f4`; `origin/gh-pages` = `b1d34666c9a33833edde51e41ed86176752494d4` | GitHub Pages (`main`, workflow): `https://town-of-provincetown.github.io/macmillan/`; Railway relay: `https://macmillan-production.up.railway.app` | `publish-prod.yml` on `prod` dispatches `deploy-pages.yml` on `gh-pages` (building `refs/heads/prod`), while `main` (`501ac42`) has a newer workflow run with progressive LOD, ChromeOS polish, and verification updates not yet promoted to `prod`. |
| `Town-of-Provincetown/pierkeeper` | `origin/prod` = `92738430878bd96e5052392cf13cedeaf1cc8cb3`; `origin/staging` = `2a7569be21b5dec5fd4504f2341f9935dd10979c`; `origin/main` = `66f655fe2c2399beb5724d216492b6d53bec5ce9` | No GitHub Pages (`404`); Railway `https://pierkeeper.com` (`prod`) and `https://staging.pierkeeper.com` (`staging`) | `staging` adds `authorityfacts`, `chart_search`, `depth_tiles_handler`, and mooring inspection/photo layers not present in `prod`. Keep staging-only capabilities strictly separated from live `prod` baselines. |
| `Town-of-Provincetown/lex` | `origin/main` = `ad64a35cf85c191b7bbd2e48d2b08c62689c69c5`; `origin/design/structure-mode` = `6dcd97d141f1a13306c310ec3d6cdc3915e24518`; `origin/gh-pages` = `4ec9e3ee0746a7d66b94711aa76932eaa7b122f5` | GitHub Pages (`gh-pages`, legacy): `https://town-of-provincetown.github.io/lex/` | `main` holds the research register and editorial workflow dispatcher; `design/structure-mode` holds the active importer/reader source; `gh-pages` holds the generated `Lex.html` (5.5 MB) and `index.html` redirect stub. |
| `Town-of-Provincetown/design-system` | `origin/main` = `a4dd5acb827db218912da8bbe1a15337b9a5d136` | GitHub Pages (`main`, legacy): `https://town-of-provincetown.github.io/design-system/` | Static charrette workshop; `bundle.py` builds optional offline `dist/Provincetown.html`. |
| `Town-of-Provincetown/data-catalog` | `production` = `ac4b68a4bc1b2c873fba3f97da79f81218c27954` | No GitHub Pages (`404`); V1 GitHub Release `v1.0.0` target | Catalog governance, schemas, validators, and release packaging repository; excluded from `keys.json`. |

---

## Complete 30-Consumer Coverage Matrix

### 1. GIS Projects, Sources & Exports (`#13`–`#20`)

| Key | Consumer / Workflow | Steward Role | Status | Reads | Outputs | Refresh Behavior | Access | V1 / V2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `parcels` | Property layers & Google Earth exports | Town GIS Steward | Active | Town 2025-05 parcels (`EPSG:2249`), MassGIS L3 FY26 M242, MassGIS Master Address Data | `property.parcels`, `property.assessments`, `property.addresses`, KML/KMZ exports | Manual periodic refresh | Mixed (`reference-only` / redacted samples) | [#13](https://github.com/Town-of-Provincetown/data-catalog/issues/13) / [#45](https://github.com/Town-of-Provincetown/data-catalog/issues/45) |
| `bathy` | Harbor survey & bathymetry processing | Harbormaster & GIS Steward | Active | CCS 2025 Harbor Survey 50cm GeoTIFF, edited working GeoTIFF (`2026-04-13`) | `survey.harbor-delivery`, `terrain.bathymetry-survey`, `terrain.bathymetry-edited` | Static delivery + manual edits | `restricted` | [#14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) / [#47](https://github.com/Town-of-Provincetown/data-catalog/issues/47) |
| `sonar` | Sidescan & target review | Harbormaster & GIS Steward | Active | CCS 2025 850 kHz HF & 550 kHz LF mosaics/lines, target revisions `rev0`/`rev1` | `survey.sidescan`, `survey.targets` | Static delivery + manual review | `restricted` | [#15](https://github.com/Town-of-Provincetown/data-catalog/issues/15) / [#49](https://github.com/Town-of-Provincetown/data-catalog/issues/49) |
| `habitat` | Habitat, boundaries & chart references | Town GIS & Conservation Steward | Active | Northeast Ocean Data `Habitat.gdb`, CCS eelgrass rev0 + Eelgrass folder, Census 2025 1:500k, NPS boundary, NOAA Chart 13249 KAP | `coast.habitat`, `coast.eelgrass-survey`, `boundaries.reference`, `chart.archive` | Static agency/survey snapshots | `reference-only` | [#16](https://github.com/Town-of-Provincetown/data-catalog/issues/16) / [#51](https://github.com/Town-of-Provincetown/data-catalog/issues/51) |
| `mooring` | Mooring review & field design projects | Harbormaster Staff | Active | Mooring Redesign (`2026-09-12`), Mooring Truth / Field Areas, Flyers/LynxLog points, Moorings folder, unreviewed imports | `harbor.mooring-evidence`, `harbor.field-design` | Manual project updates; unreviewed imports quarantined | `restricted` | [#17](https://github.com/Town-of-Provincetown/data-catalog/issues/17) / [#54](https://github.com/Town-of-Provincetown/data-catalog/issues/54) |
| `marina` | Marina reconstruction & float layouts | Harbormaster & Pier Steward | Active | 2008 & Flyers reconstructions, West Float Spaces GeoPackage (`2026-10-21`), reference point | `harbor.reconstruction`, `harbor.float-layout` | Updated per measured layout | Mixed | [#18](https://github.com/Town-of-Provincetown/data-catalog/issues/18) / [#57](https://github.com/Town-of-Provincetown/data-catalog/issues/57) |
| `access` | Chapter 91 waterfront access | Chapter 91 Working Group Steward | Active | Chapter 91 QGIS project, HHW Schofield, 1939 harbor line, Town Landings, `property.parcels`, notes | `coast.access-reference` | Manual working-group updates | `restricted` | [#19](https://github.com/Town-of-Provincetown/data-catalog/issues/19) / [#59](https://github.com/Town-of-Provincetown/data-catalog/issues/59) |
| `qgis` | Main QGIS project & field archive | Town GIS Steward | Active (with retired archive) | `property.parcels`, bathymetry, sonar, habitat/boundaries, mooring, marina | `projects.harbor` (redacted dependency map), retired QField/project dispositions | Manual desktop updates; QField retired | `restricted` | [#20](https://github.com/Town-of-Provincetown/data-catalog/issues/20) / [#60](https://github.com/Town-of-Provincetown/data-catalog/issues/60) |

### 2. Harbor Tools, Embeds & Civic Applications (`#6`–`#12`)

| Key | Consumer / Workflow | Repo & Inspected Revision | Steward Role | Status | Reads | Outputs | Refresh Behavior | Access | V1 / V2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `water` | Water Level | `tools@bc2b439` | Harbormaster Tools Maintainer | Active | NOAA NWPS `PVHM3`, NOAA CO-OPS `8446121` | `water.observed`, `water.forecast`, `water.astronomical`, `water.station-pvhm3`, live chart | Client fetch + 10-minute polling | `public` | [#6](https://github.com/Town-of-Provincetown/data-catalog/issues/6) / [#39](https://github.com/Town-of-Provincetown/data-catalog/issues/39) |
| `wind` | Wind & Tide | `tools@bc2b439` | Harbormaster Tools Maintainer | Active (unlinked) | `property.buildings`, `infrastructure.roads`, `flood.reach` (embedded snapshot) | `demo.wind-field`, `demo.tide-surge`, `demo.extra-water` | Static embedded snapshot (`2026-12-06`) | `public` | [#7](https://github.com/Town-of-Provincetown/data-catalog/issues/7) / [#40](https://github.com/Town-of-Provincetown/data-catalog/issues/40) |
| `bid` | Bid Manager | `tools@bc2b439` | Harbormaster Tools Maintainer | Active (unlinked) | `MockBidManagerApi` fixture / optional `VITE_API_BASE_URL` | `procurement.reference`, `demo.bids` | Browser `localStorage` (`ptown_bid_manager_prod_v1`) | `public` | [#8](https://github.com/Town-of-Provincetown/data-catalog/issues/8) / [#41](https://github.com/Town-of-Provincetown/data-catalog/issues/41) |
| `lean` | Lex Lean shellfish pilot | `tools@bc2b439` | Civic Code Research Maintainer | Active (unlinked) | Archived Town PDFs (`regulations_source/`) & state/town shellfish texts (`sources/`) | `law.source-editions`, town/state law records, `Pilot.lean` verification | Immutable snapshot (`2026-12-13`, SHA-256 verified) | `public` | [#9](https://github.com/Town-of-Provincetown/data-catalog/issues/9) / [#42](https://github.com/Town-of-Provincetown/data-catalog/issues/42) |
| `lex` | Lex municipal code reader | `lex@ad64a35`, `6dcd97d`, `4ec9e3e` | Civic Code Research Maintainer | Active | 4 Town PDFs owned by `lean`, curated structure manifests | `law.reader-structure`, compiled `Lex.html` | Rebuilt via `alpha.yml` on branch/dispatch | `public` | [#10](https://github.com/Town-of-Provincetown/data-catalog/issues/10) / [#43](https://github.com/Town-of-Provincetown/data-catalog/issues/43) |
| `design` | Design system workshop | `design-system@a4dd5ac` | Design System Maintainer | Active | Inline illustrative Water/Land/Services fixtures | `demo.workshop`, `dist/Provincetown.html` | Static site; browser `localStorage` (`ppc-*`) | `public` | [#11](https://github.com/Town-of-Provincetown/data-catalog/issues/11) / [#44](https://github.com/Town-of-Provincetown/data-catalog/issues/44) |
| `embeds` | Harbor Tools index & embedded views | `tools@bc2b439` | Harbormaster Tools Maintainer | Active | `water.station-pvhm3`, `views.waterfront`, `views.meeting-pack`, Windy embed/API rules | `views.harbor`, deploy-time `config.js` | Rebuilt on push to `main` via `pages.yml` | `public` | [#12](https://github.com/Town-of-Provincetown/data-catalog/issues/12) / [#70](https://github.com/Town-of-Provincetown/data-catalog/issues/70) |

### 3. MacMillan 3D Digital Twin & Telemetry (`#21`–`#30`)

All MacMillan consumers were inspected at `origin/prod` (`ce8cd11`) and `origin/main` (`501ac42`) (`gh-pages` `b1d3466`).

| Key | Consumer / Workflow | Steward Role | Status | Reads | Outputs | Refresh Behavior | Access | V1 / V2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `world` | Globe & approach imagery | MacMillan Digital Twin Maintainer | Active | NASA GIBS WMTS/WMS, EOX Sentinel-2 WMTS, MassGIS 2023 orthos | `imagery.satellite`, `imagery.aerial`, `public/data/earth/` | Live WMTS + static cached fallback | Mixed | [#21](https://github.com/Town-of-Provincetown/data-catalog/issues/21) / [#46](https://github.com/Town-of-Provincetown/data-catalog/issues/46) |
| `terrain` | Terrain & coastal structures | MacMillan Digital Twin Maintainer | Active | USGS 3DEP 1m, NOAA CUDEM 1/9 & 1/3 arcsec, `terrain.bathymetry-survey` | `terrain.elevation`, `terrain.topobathy`, `coast.structures`, LOD tiles | Static Python GIS build pipeline | `reference-only` | [#22](https://github.com/Town-of-Provincetown/data-catalog/issues/22) / [#48](https://github.com/Town-of-Provincetown/data-catalog/issues/48) |
| `built` | Buildings, roads & planning tools | MacMillan Digital Twin Maintainer | Active | MassGIS buildings, `property.parcels`/`assessments`, MassDOT + OSM, `terrain.elevation`, `imagery.aerial` | `property.buildings`, `property.landmarks`, `infrastructure.roads`, `environment.canopy` | Static Python GIS build pipeline | Mixed | [#23](https://github.com/Town-of-Provincetown/data-catalog/issues/23) / [#50](https://github.com/Town-of-Provincetown/data-catalog/issues/50) |
| `flood` | Flood comparison & exposure | MacMillan Digital Twin Maintainer | Active | `terrain.topobathy`, `coast.structures`, `property.buildings`, `infrastructure.roads`, FEMA NFHL, MA CZM MC-FRM | `flood.reach`, `flood.scenarios`, `flood.exposure`, `flood.reference` | Static GIS build + client scenario solver | `public` | [#24](https://github.com/Town-of-Provincetown/data-catalog/issues/24) / [#52](https://github.com/Town-of-Provincetown/data-catalog/issues/52) |
| `marine` | Marine operations | MacMillan Digital Twin Maintainer | Active | `terrain.bathymetry-survey`, `coast.eelgrass-survey`, MassDEP Eelgrass, `water.*`, `property.landmarks`, `infrastructure.pier`, USCG | `marine.harbor-depth`, `marine.navigation`, `coast.eelgrass-state` | Static build + dynamic tide depth | Mixed | [#25](https://github.com/Town-of-Provincetown/data-catalog/issues/25) / [#53](https://github.com/Town-of-Provincetown/data-catalog/issues/53) |
| `weather` | Live conditions | MacMillan Digital Twin Maintainer | Active | `water.observed`/`forecast`/`astronomical`/`station-pvhm3`, NWS `KPVC` METAR, Open-Meteo Weather & Marine | `weather.current`, `wind.observed`, `wind.model`, `water.waves` | Live browser fetch with fallback defaults | `public` | [#26](https://github.com/Town-of-Provincetown/data-catalog/issues/26) / [#55](https://github.com/Town-of-Provincetown/data-catalog/issues/55) |
| `replay` | Harbor history & shoreline | MacMillan Digital Twin Maintainer | Active | `water.astronomical`, `weather.current`/`wind.observed` (IEM ASOS PVC), MA Shoreline Change | `coast.shoreline`, `harbor.replay`, `public/data/replay/` | Static historical replay archive | `public` | [#27](https://github.com/Town-of-Provincetown/data-catalog/issues/27) / [#58](https://github.com/Town-of-Provincetown/data-catalog/issues/58) |
| `pier` | Pier inspection & GIS registry | Harbormaster & Pier Engineering Steward | Active | As-built/marina plans, inspection fixtures, `harbor.float-layout` | `infrastructure.pier`, `infrastructure.asset-registry`, `public/data/pier/` & `.qml` | Static versioned registry | `public` | [#28](https://github.com/Town-of-Provincetown/data-catalog/issues/28) / [#62](https://github.com/Town-of-Provincetown/data-catalog/issues/62) |
| `relay` | Telemetry & live status | Harbormaster & Pier Ops Steward | Active | `infrastructure.asset-registry`, authenticated edge-bridge/email-parser events | `operations.asset-status`, SSE `/api/stream`, `/api/status`, live QGIS feeds | Real-time SSE + 300s `comm_lost` watchdog | `restricted` | [#29](https://github.com/Town-of-Provincetown/data-catalog/issues/29) / [#64](https://github.com/Town-of-Provincetown/data-catalog/issues/64) |
| `pack` | 2D map, offline pack & exports | MacMillan Digital Twin Maintainer | Active | All MacMillan runtime layers (`world` through `relay`) | `views.waterfront`, `views.meeting-pack`, Cache Storage pack, `?map=2d`, ROI exports | On-demand Cache Storage pack w/ SHA-256 check | `public` | [#30](https://github.com/Town-of-Provincetown/data-catalog/issues/30) / [#66](https://github.com/Town-of-Provincetown/data-catalog/issues/66) |

### 4. PierKeeper Platform (`#31`–`#35`)

All PierKeeper consumers were inspected at `origin/prod` (`9273843`), `origin/staging` (`2a7569b`), and `origin/main` (`66f655fe`).

| Key | Consumer / Workflow | Steward Role | Status | Reads | Outputs | Refresh Behavior | Access | V1 / V2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `chart` | Tideline basemap | PierKeeper Platform Maintainer | Active | Protomaps New England, NOAA ENC `DEPARE`, OSM, Esri World Imagery, `chart.archive` | `basemap.street`, `basemap.nautical`, `.pmtiles` archives | Manual `scripts/chart/build.sh` + runtime fallback | `public` | [#31](https://github.com/Town-of-Provincetown/data-catalog/issues/31) / [#56](https://github.com/Town-of-Provincetown/data-catalog/issues/56) |
| `towns` | Town directory & authority views | PierKeeper Platform Maintainer | Active | US Census TIGER 2024 COUSUB, `boundaries.reference`, staging `authorityfacts` | `boundaries.municipal`, `municipality.public-facts`, gzip GeoJSON | Manual `scripts/towns/build.sh` + `/migrate` SHA-256 sync | Mixed | [#32](https://github.com/Town-of-Provincetown/data-catalog/issues/32) / [#61](https://github.com/Town-of-Provincetown/data-catalog/issues/61) |
| `surveys` | Survey import & depth overlays | PierKeeper Platform Maintainer | Active | Survey/sonar contract patterns, `basemap.*`, tenant-uploaded rasters | `survey.layer-contract`, `survey.depth-tile` | Event-driven ingest + on-demand tile rendering | `restricted` | [#33](https://github.com/Town-of-Provincetown/data-catalog/issues/33) / [#63](https://github.com/Town-of-Provincetown/data-catalog/issues/63) |
| `inventory` | Harbor map & inventory | PierKeeper Platform & Harbormaster Steward | Active | `harbor.mooring-evidence`, `harbor.field-design`, `infrastructure.asset-registry`, `basemap.*`, `boundaries.municipal`, `survey.depth-tile` | `harbor.places`, `harbor.asset-types` | Live PostGIS transactional queries (RLS) | Mixed | [#34](https://github.com/Town-of-Provincetown/data-catalog/issues/34) / [#65](https://github.com/Town-of-Provincetown/data-catalog/issues/65) |
| `permits` | Permits, vessels & service workflows | PierKeeper Platform & Harbormaster Steward | Active | `municipality.public-facts`, `harbor.places`, `harbor.asset-types`, transactional tenant records (excluded) | `harbor.permit-reference`, `harbor.vessel-types` | Live transactional API; reference schemas only in catalog | `restricted` | [#35](https://github.com/Town-of-Provincetown/data-catalog/issues/35) / [#67](https://github.com/Town-of-Provincetown/data-catalog/issues/67) |

---

## Explicit Dispositions (Links, Routes, Generated Copies, Archives & Supplementary Holdings)

1. **Directories with only links:**
   - `tools/index.html` (`bc2b439`) links only `water-level/`; accounted for under `embeds` (`#12` / `#70`).
   - `lex` `gh-pages:index.html` (`4ec9e3e`) is a 299-byte redirect stub forwarding to `Lex.html`; accounted for under `lex` (`#10` / `#43`).
2. **Hidden / unlinked routes & alternate entry modes:**
   - `tools/wind-and-tide/index.html`, `tools/bid-manager/`, and `tools/lex-lean/` are omitted from `tools/index.html` navigation but present in `origin/prod` (`bc2b439`) and the GitHub Pages artifact. Each retains its dedicated V1/V2 pair (`#7`/`#40`, `#8`/`#41`, `#9`/`#42`) and route disposition under `embeds` (`#12`/`#70`). Note that `bid-manager/` is not compiled into a built `dist/` during `pages.yml` deployment (raw source directory is uploaded, while `scripts/build-standalone.mjs` produces a standalone HTML bundle).
   - `macmillan` query parameters (`?map=2d`, `?asset=`, `?relay=`, `?lod=progressive`, `?benchmark=1`) are alternate view routes inside the single MacMillan SPA (`pack` `#30`, `relay` `#29`, `pier` `#28`), not independent deployments.
3. **Generated copies & build outputs:**
   - `lex` `origin/gh-pages:Lex.html` (`4ec9e3e`) is generated from `origin/design/structure-mode` (`6dcd97d`) via `.github/workflows/alpha.yml` (`lex` `#10`).
   - `macmillan/public/data/**` and `macmillan/gh-pages` (`b1d3466`) are deterministic build outputs of `pipeline/*.py` and `deploy-pages.yml` (`#21`–`#28`, `#30`).
   - `design-system/dist/Provincetown.html` is an optional single-file offline bundle produced by `bundle.py` (`design` `#11`).
   - `pierkeeper` `dist/chart-tiles/*.pmtiles` (`chart` `#31`), `backend/internal/towns/*.geojson.gz` (`towns` `#32`), and staff GIS Google Earth KML/KMZ parcel derivatives (`parcels` `#13`) are generated outputs of their owning workflows.
4. **Archives, retired artifacts & companion scaffolds:**
   - The retired QField sync package and superseded QGIS projects are preserved read-only under `qgis` (`#20` / `#60`) and excluded from automatic refresh.
   - `macmillan/build/` (`build_digital_twin.py`, `viewer_template.html`, `MacMillan_Pier_3D_Model.obj`) is retired/superseded by the Vite/Three.js digital twin (`pack` `#30`, `pier` `#28`).
   - `tools` development branches (`wip`–`wip6`, `codex/lex-lean`, `setup-environment`) are historical pre-merge branches superseded by `prod`/`main` (`bc2b439`).
   - `macmillan/pilot/` (`edge-bridge/`, `email-parser/`, `qr/`) and `macmillan/gis/qgis/` are companion telemetry/QGIS adapters covered under `relay` (`#29`), `pier` (`#28`), and `qgis` (`#20`).
5. **Supplementary GIS folders outside the primary GIS library:**
   - **Chapter 91 Working Group** folder -> `access` (`#19` / `#59`).
   - **Moorings** folder -> `mooring` (`#17` / `#54`).
   - **Conservation and Environment / Eelgrass** folder -> `habitat` (`#16` / `#51`).
6. **Staging vs Production branch divergences:**
   - `pierkeeper` `origin/staging` (`2a7569b`) includes authority research (`authorityfacts`), chart search, depth tiles handler, and mooring inspection/photo workflows not present on `origin/prod` (`9273843`).
   - `macmillan` `origin/main` (`501ac42`) includes progressive LOD and ChromeOS software polish not yet promoted to `origin/prod` (`ce8cd11`).
   - `lex` separates `origin/main` (`ad64a35`, research register) from `origin/design/structure-mode` (`6dcd97d`, reader source) and `origin/gh-pages` (`4ec9e3e`, compiled deployment).

---

## Unresolved Items & V1 Release Gate

- **Unmapped consumers:** None (`0`). No new V1/V2 issue pairs are needed beyond `#6`–`#35` and `#39`–`#70`.
- **Open steward confirmations (tracked in owning survey issues & `#3`):**
  - `bathy` (`#14`): provenance and active edition selection between source CCS survey delivery and edited working grid.
  - `mooring` (`#17`): review disposition of external unreviewed mooring imports.
  - `access` (`#19`): restriction confirmation for Chapter 91 working notes.
  - `qgis` (`#20`): confirmation of active desktop QGIS project layer bindings.
  - `relay` (`#29`): live telemetry endpoint access policy confirmation.
  - `towns` (`#32`): staging authority-research publication scope vs production.
- **V1 Release Gate (`#37`):** `scripts.catalog` must report `coverage.json` with `"missing": []` and `"unexpected": []` against `inventory/coverage/keys.json` after all 30 survey manifests (`inventory/<key>/dependencies.json`) are merged.
