# Staff GIS Register Reconciliation

This page reconciles the December 14, 2026 staff **GIS and Map Data Catalog** register (**33 rows**) against read-only inspection of the Town's controlled GIS library (library README refreshed `2026-12-01`) and supplementary Town GIS folders for Milestone 1 (`#3`).

The private staff path crosswalk stays outside the public repository. Committed artifacts (`inventory/gis-register/reconciliation.json`, `inventory/gis-register/summary.json`, and this report) use anonymous row keys (`gis-reg-01` through `gis-reg-33`), stable V1 catalog IDs (`2026-12-14.1`), and redacted metadata with zero internal paths, folder hierarchies, personal names, or operational mooring/owner details.

## Aggregate Reconciliation Counts

| Dimension | Breakdown | Total |
| --- | --- | ---: |
| **By tier** | `source`: 14 · `working`: 9 · `project`: 3 · `field-package`: 1 · `export`: 2 · `other`: 4 | **33** |
| **By register status** | `current`: 28 · `to-review`: 2 · `superseded`: 3 | **33** |
| **By holding availability** | `verified`: 28 · `missing`: 1 (`gis-reg-13`) · `external`: 4 (`gis-reg-30`–`33`, outside primary library) | **33** |
| **By publication clearance** | `candidate`: 24 · `approved`: 0 (granted per-record by `#13`–`#20`) · `excluded`: 9 | **33** |

### Primary Library Holding Totals (Read-Only Sweep)

| Library Area | Files | Bytes | Notes |
| --- | ---: | ---: | --- |
| Source tier (`source`) | 7,247 | 6,289,700,352 (~5.86 GiB) | Immutable upstream deliveries (CCS, MassGIS, Town, NPS, Census, Northeast Ocean Data); `structures25` absent |
| Working tier (`working`) | 26 | 158,100,781 (~150.8 MiB) | Staff-edited working layers, reconstructions, float layouts, mooring boundaries/exports |
| Project tier (`project`) | 21 | 8,042,112 (~7.7 MiB) | 2 current active projects + 18 superseded project files/backups |
| Field package tier (`field-package`) | 18 | 2,091,129,423 (~1.95 GiB) | Retired QFieldSync archive (`2026-12-02`) retained for reference only |
| Export tier (`export`) | 3 | 2,407,064 (~2.3 MiB) | 3 Google Earth parcel KMZs (MassGIS FY26 standard/web + Town 2025) |
| Duplicate quarantine | 7,824 | 21,230,574,034 (~19.77 GiB) | Verified duplicates awaiting manual staff cleanup |
| Reorganization tools | 22 | 15,132,318 (~14.4 MiB) | Library reorg scripts, move lists, and probe logs |

## Domain Issue Routing (`#13`–`#20`)

| V1 Issue | Owner Key | Initial Table (`docs/inventory.md`) | Reconciled Rows | Mapped Catalog IDs |
| --- | --- | ---: | ---: | --- |
| [#13](https://github.com/Town-of-Provincetown/data-catalog/issues/13) | `parcels` | 7 | **6** | `property.parcels`, `property.assessments` (plus missing `structures25` note) |
| [#14](https://github.com/Town-of-Provincetown/data-catalog/issues/14) | `bathy` | 3 | **3** | `survey.harbor-delivery`, `terrain.bathymetry-survey`, `terrain.bathymetry-edited` |
| [#15](https://github.com/Town-of-Provincetown/data-catalog/issues/15) | `sonar` | 4 | **4** | `survey.sidescan`, `survey.targets` |
| [#16](https://github.com/Town-of-Provincetown/data-catalog/issues/16) | `habitat` | 5 | **5** | `coast.eelgrass-survey`, `coast.habitat`, `boundaries.reference`, `chart.archive` |
| [#17](https://github.com/Town-of-Provincetown/data-catalog/issues/17) | `mooring` | 6 | **7** | `harbor.mooring-evidence`, `harbor.field-design` |
| [#18](https://github.com/Town-of-Provincetown/data-catalog/issues/18) | `marina` | 4 | **4** | `harbor.float-layout`, `harbor.reconstruction` |
| [#19](https://github.com/Town-of-Provincetown/data-catalog/issues/19) | `access` | 1 | **1** | `coast.access-reference` |
| [#20](https://github.com/Town-of-Provincetown/data-catalog/issues/20) | `qgis` | 3 | **3** | `projects.harbor` |

**Note on `#13` vs `#17` count reconciliation:** `docs/inventory.md` provisionally listed 7 rows under `parcels` and 6 under `mooring`. Reconciling against the register's `Moorings` theme and V1 `#17` scope assigns `gis-reg-17` (*LynxLog property points*) to `#17` (`mooring`), yielding 6 rows for `#13` (where `gis-reg-28` spans two FY26 KMZ export files) and 7 rows for `#17`.

## Flagged Findings

### (a) Same-Name Bathymetry Pair (`gis-reg-02` vs `gis-reg-15` -> `#14`)
- **Source delivery (`gis-reg-02`):** `terrain.bathymetry-survey` — `4608 x 4864` Float32 GeoTIFF (`EPSG:6348`, 0.5 m grid), `89,712,367` bytes, single TIFF IFD, mtime `2025-11-19T18:09:46Z`, SHA-256 prefix `8cd939c52e82bfda`, GDAL Band 1 checksum `16770` (`min -19.080`, `max -0.189`, `nodata -99999`).
- **Edited working copy (`gis-reg-15`):** `terrain.bathymetry-edited` — same filename, dimensions (`4608 x 4864`), origin, 0.5 m grid, `EPSG:6348` CRS, and Band 1 full-resolution checksum (`16770`), but rewritten `2026-04-13T16:00:53Z` at `120,650,393` bytes (SHA-256 prefix `e04963d74a41ad63`) with 8 TIFF IFDs (1 full-res + 7 internal reduced-resolution pyramid overviews down to `36 x 38`).
- **Impact:** Both the main QGIS project (`gis-reg-26`) and active working projects bind to `gis-reg-15`, whereas the retired QField package (`gis-reg-27`) bundles an `89,712,367`-byte copy matching `gis-reg-02`. Because the `2026-04-13` rewrite reason is undocumented, `#14` (`bathy`) must run a full pixel-by-pixel comparison, document provenance, and record steward edition selection without overwriting either copy.

### (b) Missing `structures25` in Source Holdings (`gis-reg-13` -> `#13`)
- `Town structures 2025 (structures25)` was offered by Town GIS alongside `parcels25` on `2026-12-01` and decided on `2026-12-02` not to obtain or file.
- Read-only inspection confirms **0 structure files** exist in Town source holdings (`parcels20.shp` only, 2,383 parcel polygons). `#13` (`parcels`) must explicitly document this absence; downstream building footprints and coastal structures are owned separately by `#23` (`property.buildings`) and `#22` (`coast.structures`).

### (c) Historical QField Package & Superseded Projects (`gis-reg-27`, `gis-reg-24`, `gis-reg-26` -> `#20`)
- **Retired QField package (`gis-reg-27`):** `~1.95 GiB` (`2,091,129,423` bytes across 18 files) retired `2026-12-02`. It holds its own duplicated copies of NOAA Chart 13249, bathymetry, sidescan mosaics, eelgrass, sonar targets, and mooring GeoPackages; 17 of 25 layers in its cloud QGS project fail to resolve (including missing mooring permits, habitat, and third-party GPS layers). Excluded from automatic refresh.
- **Superseded QGIS projects (`gis-reg-24`):** 18 archived `.qgs`, `.qgz`, `.qgs~`, and attachment files (`2025-12` to `2026-10`) retain pre-`2026-12-01` paths and do not resolve in the current library layout.
- **Active main project caveat (`gis-reg-26`):** `Pier and Harbor QGIS Project (main)` (`55` layers, `EPSG:4326`) has 1 ephemeral local-session GeoJSON reference (`hand_points`) outside the library that will become unavailable once that session folder clears.

### (d) External & Unreviewed Mooring Imports (`gis-reg-16`, `17`, `22`, `31`, `33` -> `#17`)
- **Awaiting review (`to-review`):** `gis-reg-22` (*Online mooring data export and points*, 503 CSV rows / 207 columns + 523 `EPSG:4326` GeoPackage points) and `gis-reg-33` (*Other mooring KML, KMZ and GeoJSON*, spanning external MyMaps, rental field, and meeting exports, including a **0-byte** `Rental Mooring Fields.geojson`).
- **Operational/PII exclusions:** `gis-reg-17` (*LynxLog property points*, 314 CSV rows) and `gis-reg-22` contain holder, personal contact, credential, billing, or vessel registration columns; `gis-reg-32` draft parcelization (`21` parcels) includes a `holder` column; `gis-reg-16` is an unverified third-party GPS KMZ. All raw PII/operational exports are marked `excluded` for public publication (`#17` may publish only metadata and synthetic/redacted fixtures).
- **Split folder & broken cloud shortcut (`gis-reg-31`):** The register entry conflates two sibling mooring folders outside the primary library (`Mooring Truth Project` and `2026 Mooring Redesign`), and the 9-layer Mooring Truth `.qgz` references an external cloud-shortcut GeoPackage that does not resolve locally.

### (e) Additional GIS Folders & Anomalies Outside the Primary Register
Seven additional GIS/map collections were verified outside the 33-row register (all read-only):
1. **Conservation & Environment — Eelgrass** (noted in library README): CCS bathymetry KML/KMZ drafts, Stage Harbor GeoTIFF/KMZ scans, `Dynamic_Grid_2.tif`, and eelgrass MOA/research documents (`#16`).
2. **Harbor Floor Sidescan Survey project & contract records** (cited in `gis-reg-01`): 18 files including contract records plus KML, KMZ, and GeoTIFF derivatives (`#14`).
3. **Static Maps collection**: 26 map PDFs/JPEGs/PNGs (2014/2025 sidescan, bathymetry, eelgrass prints, jurisdiction maps, Town Landings graphic, NAVD88 vs MLLW figure) (`#15`).
4. **Harbor Line Historical Research & Massachusetts Harbor Lines Atlas**: historical research site and atlas repository containing a built GeoJSON distribution (`#19`).
5. **Chapter 91 Shared Shoreline — Information Plaques**: contains `1127_geocoded_final.gpkg` (82 features, `EPSG:4326`) with public-access signage fields alongside licensee columns (`#19`).
6. **Partner & neighboring municipal GIS deliverables**: neighboring Town of Wellfleet KML/KMZ files, UMass Boston Urban Harbors Institute KMZ/shapefile, and miscellaneous commission/archive GeoTIFF/KML files (`#16`).
7. **Library duplicate quarantine & reorg tools**: 7,824 quarantined duplicate files (`~19.77 GiB`) and 22 reorganization/probe scripts inside the GIS library (`#20`).

Additional register metadata discrepancies verified on disk:
- **MassGIS M242 CRS (`gis-reg-09`):** The register lists `EPSG:2249`, whereas the live M242 shapefile `.prj` files verify as `EPSG:26986` (`NAD83 / Massachusetts Mainland` meters).
- **Duplicate `parcels25` (`gis-reg-12` vs `gis-reg-30`):** The Town parcels shapefile in Chapter 91 (`parcels20.shp`, 2,383 features) is byte-for-byte identical (matching SHA-256) to the `source` copy (`gis-reg-12`).
- **Unprojected Chapter 91 export (`gis-reg-30`):** `Chapter_91.shp` (`2,379` features) has no `.prj` sidecar and includes licensee/note columns requiring allowlist review in `#19`.

## 33-Row Register Crosswalk (`gis-reg-01`–`gis-reg-33`)

| Row Key | Register Title | Catalog ID (`2026-12-14.1`) | Provider | Tier | Register Status | Availability | Clearance | Format(s) | CRS | Vintage | V1 Issue |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gis-reg-01` | CCS 2025 harbor survey delivery (full) | `survey.harbor-delivery` | CCS | `source` | `current` | `verified` | `candidate` | GeoTIFF, Shapefile, KMZ, JPG, PDF, MPKX, QGZ | `EPSG:6348` | 2025-10 / 2025-11 | `#14` |
| `gis-reg-02` | CCS bathymetry 50 cm | `terrain.bathymetry-survey` | CCS | `source` | `current` | `verified` | `candidate` | GeoTIFF | `EPSG:6348` | 2025 | `#14` |
| `gis-reg-03` | CCS eelgrass boundaries rev0 | `coast.eelgrass-survey` | CCS | `source` | `current` | `verified` | `candidate` | Shapefile | `EPSG:6348` | 2025 | `#16` |
| `gis-reg-04` | CCS individual sidescan lines | `survey.sidescan` | CCS | `source` | `current` | `verified` | `candidate` | GeoTIFF | `EPSG:6348` | 2025-10 | `#15` |
| `gis-reg-05` | CCS mooring field targets (rev0, rev1, extra rev0) | `survey.targets` | CCS | `source` | `current` | `verified` | `candidate` | Shapefile | `EPSG:6348` | 2025 to 2026-06 | `#15` |
| `gis-reg-06` | CCS sidescan mosaics, 850 kHz (HF) and 550 kHz (LF) | `survey.sidescan` | CCS | `source` | `current` | `verified` | `candidate` | GeoTIFF | `EPSG:6348` | 2025 rev1 | `#15` |
| `gis-reg-07` | CCS target catalog | `survey.targets` | CCS | `source` | `current` | `verified` | `candidate` | GeoTIFF, JPG, KMZ, PDF | `EPSG:6348`, `EPSG:4326` | 2025 | `#15` |
| `gis-reg-08` | Cape Cod National Seashore boundary | `boundaries.reference` | NPS | `source` | `current` | `verified` | `candidate` | File GDB, Shapefile, GeoPackage, GeoJSON | `EPSG:26986` | 2026-08 | `#16` |
| `gis-reg-09` | MassGIS L3 parcels and assessing FY26 (M242) | `property.parcels` (`property.assessments`) | MassGIS | `source` | `current` | `verified` | `candidate` | Shapefile | `EPSG:26986` (reg: `EPSG:2249`) | FY26 (CY26) | `#13` |
| `gis-reg-10` | NOAA chart 13249 | `chart.archive` | NOAA (via CCS) | `source` | `current` | `verified` | `candidate` | KAP | WGS84 Global Mercator | 2025 delivery | `#16` |
| `gis-reg-11` | Northeast Ocean Data habitat | `coast.habitat` | Northeast Ocean Data Portal | `source` | `current` | `verified` | `candidate` | File GDB | `EPSG:4269`, `EPSG:3438` | 2021 to 2026 | `#16` |
| `gis-reg-12` | Town parcels 2025 (parcels25) | `property.parcels` | Town of Provincetown GIS | `source` | `current` | `verified` | `candidate` | Shapefile | `EPSG:2249` | 2025-05 | `#13` |
| `gis-reg-13` | Town structures 2025 (structures25) | — *(not acquired)* | Town of Provincetown GIS | `source` | `superseded` | `missing` | `excluded` | Shapefile | — | 2025 | `#13` |
| `gis-reg-14` | US counties and county subdivisions 500k | `boundaries.reference` | US Census Bureau | `source` | `current` | `verified` | `candidate` | Shapefile | `EPSG:4269` | 2025 | `#16` |
| `gis-reg-15` | Bathymetry 50 cm, edited copy | `terrain.bathymetry-edited` | Harbormaster staff | `working` | `current` | `verified` | `candidate` | GeoTIFF | `EPSG:6348` | Rewritten 2026-04-13 | `#14` |
| `gis-reg-16` | Flyers boats GPS places | `harbor.mooring-evidence` | Flyers Boatyard | `working` | `current` | `verified` | `excluded` | KMZ | `EPSG:4326` | 2025-12-04 | `#17` |
| `gis-reg-17` | LynxLog property points | `harbor.mooring-evidence` | Harbormaster staff | `working` | `current` | `verified` | `excluded` | CSV | `EPSG:4326` | 2026-06-08 | `#17` |
| `gis-reg-18` | MacMillan West float spaces | `harbor.float-layout` | Harbormaster staff | `working` | `current` | `verified` | `candidate` | GeoPackage | `EPSG:2249` | 2026-10-21 | `#18` |
| `gis-reg-19` | Marina 2008 and Flyers field reconstructions | `harbor.reconstruction` | Harbormaster staff | `working` | `current` | `verified` | `candidate` | GeoJSON | `EPSG:4326` | 2026-09 | `#18` |
| `gis-reg-20` | MassGIS parcels FY26, WGS84 | `property.parcels` (`property.assessments`) | Harbormaster staff | `working` | `current` | `verified` | `candidate` | Shapefile | `EPSG:4326` | FY26 | `#13` |
| `gis-reg-21` | Mooring Redesign study boundary | `harbor.field-design` | Harbormaster staff | `working` | `current` | `verified` | `candidate` | GeoPackage | `EPSG:2249` | 2026-09-12 | `#17` |
| `gis-reg-22` | Online mooring data export and points | `harbor.mooring-evidence` | Harbormaster staff | `working` | `to-review` | `verified` | `excluded` | CSV, GeoPackage | `EPSG:4326` | 2025-12 | `#17` |
| `gis-reg-23` | Reference point N42 02.891 W070 11.132 | `harbor.float-layout` | Harbormaster staff | `working` | `current` | `verified` | `candidate` | GeoJSON | `EPSG:4326` | 2026-09-09 | `#18` |
| `gis-reg-24` | Earlier QGIS project versions | `projects.harbor` | Harbormaster staff | `project` | `superseded` | `verified` | `excluded` | QGS, QGZ | Mixed | 2025-12 to 2026-10 | `#20` |
| `gis-reg-25` | Marina Reconstruction project | `harbor.reconstruction` | Harbormaster staff | `project` | `current` | `verified` | `candidate` | QGS | `EPSG:4326` | 2026-12-01 | `#18` |
| `gis-reg-26` | Pier and Harbor QGIS Project (main) | `projects.harbor` | Harbormaster staff | `project` | `current` | `verified` | `candidate` | QGZ | `EPSG:4326` | 2026-12-01 | `#20` |
| `gis-reg-27` | QField package (Provincetown Harbormaster) | `projects.harbor` | Harbormaster staff | `field-package` | `superseded` | `verified` | `excluded` | QGS, GeoPackage, GeoTIFF, KAP | `EPSG:6348` | 2026-04 to 2026-06 | `#20` |
| `gis-reg-28` | Parcels FY26 KMZ (MassGIS) | `property.parcels` | Harbormaster staff | `export` | `current` | `verified` | `candidate` | KMZ | `EPSG:4326` | FY26 | `#13` |
| `gis-reg-29` | Town parcels 2025 KMZ | `property.parcels` | Harbormaster staff | `export` | `current` | `verified` | `candidate` | KMZ | `EPSG:4326` | 2025-05 | `#13` |
| `gis-reg-30` | Chapter 91 layers | `coast.access-reference` | Town Ch. 91 Working Group | `other` | `current` | `external` | `candidate` | Shapefile, QGZ | `EPSG:26986`, `EPSG:2249` | Various | `#19` |
| `gis-reg-31` | Mooring Truth Project and Mooring Field Areas projects | `harbor.field-design` | Harbormaster staff | `other` | `current` | `external` | `excluded` | QGZ | `EPSG:4326`, `EPSG:6348` | 2026-12-01 | `#17` |
| `gis-reg-32` | Mooring field areas draft and parcelization | `harbor.field-design` | Harbormaster staff | `other` | `current` | `external` | `excluded` | GeoPackage | `EPSG:2249`, `EPSG:6348` | 2026-09-12 | `#17` |
| `gis-reg-33` | Other mooring KML, KMZ and GeoJSON | `harbor.mooring-evidence` | Harbormaster staff / External | `other` | `to-review` | `external` | `excluded` | KML, KMZ, GeoJSON | `EPSG:4326` | 2025 to 2026 | `#17` |
