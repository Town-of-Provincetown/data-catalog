# Provincetown Data Catalog — Release `v1.0.0` (Release Candidate)

- **Version / Tag:** `v1.0.0`
- **Baseline Date:** `2026-12-14`
- **Canonical Edition:** `2026-12-14.1`
- **Schema Version:** `1`
- **Target Branch:** `production` (base commit `ac4b68a4bc1b2c873fba3f97da79f81218c27954`)
- **Milestone / Issues:** Milestone 1 (`#37` V1 Release Packaging) -> V2 Pinning Target [`#38`](https://github.com/Town-of-Provincetown/data-catalog/issues/38) (`#39`–`#71`)
- **Status:** Local release packaging and verification complete; ready for PR review (`@provincetown-harbormaster` CODEOWNERS approval for `/releases/`), merge to `production`, annotated Git tag `v1.0.0`, and GitHub Release publication.

---

## 1. Release Summary & Build Determinism

`releases/v1/` packages the complete Milestone 1 catalog build verified by `scripts/catalog`:

| Metric | Verified Value | Notes |
| --- | ---: | --- |
| Catalog records | **80** | Across `79` logical IDs (`67` `approved`, `11` `candidate`, `2` `excluded`, `1` `supersedes` edge; canonical edition `2026-12-14.1`) |
| Consumer dependency manifests | **30** | `137` `reads` edges; `0` unresolved reads; `0` missing `consumers` bindings |
| Coverage census (`#2`) | **30 keys** | `missing: []`, `unexpected: []` against `inventory/coverage/keys.json` |
| Distribution breakdown | **80** | `39` `file`, `19` `reference`, `13` `metadata`, `9` `service` |
| Synthetic fixtures | **14** | `66` non-synthetic records; all `simulation`/`scenario`/`example` labeled `synthetic: true` |
| Staff GIS register (`#3`) | **33 rows** | `24` `candidate` rows mapped across `#13`–`#20`; `9` `excluded` rows quarantined |
| Double-build determinism | **Byte-identical** | Clean builds to `/private/tmp/v1-build-1` and `/private/tmp/v1-build-2` match byte-for-byte across `index.json`, `coverage.json`, and `summary.md` |

Release bundle artifacts in `releases/v1/`:
- [`index.json`](index.json) (`331,118` bytes, SHA-256 `b271f083aa2c37adfce920764b4778e31dab6a93579ea6a2851fc96fdcf99633`)
- [`coverage.json`](coverage.json) (`771` bytes, SHA-256 `f1d44a433ac18717ee9bdf0f69efbe70e9045010f53c410984edce7671f553b2`)
- [`summary.md`](summary.md) (`4,746` bytes, SHA-256 `cf7581fa25e21c018343e2cea8e83868e5d84e0417f059b81a796cb867a2d325`)
- [`manifest.json`](manifest.json) (machine-readable release manifest, SHA-256 `36d75be42a997124585fce04d2806efa8b1980553dc05ef3f37eb1427a06a772`)
- [`checksums.sha256`](checksums.sha256) (SHA-256 digests for all 4 release artifacts and all 39 `file`-distributed datasets under `products/*/data/*`)
- [`test_release.py`](test_release.py) (deterministic release verification, privacy/leakage, and isolated offline read test suite)
- [`test_deep_privacy.py`](test_deep_privacy.py) (deep privacy, staff-hierarchy redaction, and withheld-field regression suite)

---

## 2. Provenance, Coverage & Attribution

All 30 active consumer surveys (`#6`–`#35`), the consumer census (`#2`), staff GIS register reconciliation (`#3`), coordinate/datum/time standards (`#5`), and cross-survey relationship registry (`#36`) are reconciled without ambiguity:

- **Foundations & Standards (`#2`, `#3`, `#5`, `#36`):**
  - [`docs/coverage.md`](../../docs/coverage.md) reconciles all 6 `Town-of-Provincetown` repositories, GitHub Pages and Railway deployments, unlinked routes, and supplementary GIS folders into 30 active keys (`inventory/coverage/keys.json`).
  - [`docs/gis-register.md`](../../docs/gis-register.md) reconciles all 33 staff GIS register rows (`gis-reg-01`–`gis-reg-33`): `14` source, `9` working, `3` project, `1` field-package, `2` export, `4` other (`28` current, `2` to-review, `3` superseded; `28` verified, `1` missing, `4` external). The initial provisional table in `docs/inventory.md` (`7` rows for `parcels`, `6` for `mooring`) was reconciled to `6` for `#13` (`parcels`) and `7` for `#17` (`mooring`, assigning `gis-reg-17` *LynxLog property points* to `#17`).
  - [`standards/reference/`](../../standards/reference/) defines canonical `EPSG:2249`, `EPSG:26986`, `EPSG:4326`, MacMillan Town World Frame (`E0=1013485.78`, `N0=2846356.57`, `S0=291.05`, `AZ_DEG=129.2025`), vertical datums (`NAVD88`, `MLLW`, `MLW`), UTC storage, `America/New_York` DST transitions, and wind conventions.
  - [`reports/reconciliation/v1-reconciliation.md`](../../reports/reconciliation/v1-reconciliation.md) and [`registry/relationships/graph.json`](../../registry/relationships/graph.json) verify `57` direct `record.parents` edges, `1` `supersedes` edge (`harbor.mooring-evidence@2026-12-14.1` superseding `2026-12-14.0`), `23` cross-datum/cross-unit lineage edges, and `137` manifest `reads` edges.
- **Harbor Tools & Civic Applications (`#6`–`#12`):** NOAA NWPS `PVHM3` & CO-OPS `8446121` (`water`), Wind & Tide synthetic simulations (`wind`), Bid Manager procurement reference & demo fixtures (`bid`), pinned Town/State law PDFs and shellfish pilot (`lean`, `lex`), Design System workshop (`design`), and Harbor Tools embed index (`embeds`).
- **Town GIS Sources & Projects (`#13`–`#20`):** Town 2025 & MassGIS L3 FY26 parcels (`parcels`), CCS 2025 bathymetry source vs edited copy (`bathy`), sidescan & sonar targets (`sonar`), habitat, eelgrass, boundaries, & historical chart (`habitat`), mooring evidence & field design (`mooring`), marina reconstructions & float layouts (`marina`), Chapter 91 waterfront access (`access`), and main QGIS project & retired QField archive (`qgis`).
- **MacMillan Digital Twin (`#21`–`#30`):** Global/aerial imagery (`world`), 3DEP/CUDEM topobathy & coastal structures (`terrain`), buildings, landmarks, roads & canopy (`built`), connected-water flood reach & exposure (`flood`), harbor depth, nav aids & MassDEP eelgrass (`marine`), KPVC METAR & Open-Meteo conditions (`weather`), Long Point shoreline & replay archive (`replay`), pier geometry & infrastructure registry (`pier`), telemetry contract (`relay`), and waterfront map & 125-file offline meeting pack (`pack`).
- **PierKeeper Platform (`#31`–`#35`):** Protomaps & NOAA ENC nautical tiles (`chart`), TIGER 2024 municipal boundaries & public facts (`towns`), survey ingest contract & depth tiles (`surveys`), harbor places & asset types (`inventory`), and permit & vessel vocabularies (`permits`).
- **Key Upstream Attributions:** NOAA National Water Prediction Service (NWPS), NOAA CO-OPS, NOAA Office of Coast Survey (ENC), U.S. Geological Survey (USGS 3DEP / Shoreline Change), U.S. Census Bureau (TIGER/Line & Cartographic Boundaries), National Park Service, MassGIS (Bureau of Geographic Information), MassDOT, MassDEP, Massachusetts CZM, Center for Coastal Studies (CCS), OpenStreetMap contributors, Protomaps, NASA GIBS, EOX Sentinel-2, Open-Meteo (CC BY 4.0 non-commercial), and Town of Provincetown Harbormaster & GIS Staff.

---

## 3. Exclusions & Quarantined Holdings

V1 strictly enforces public-safe publication boundaries (`0` approved records with `distribution.kind == "metadata"`, `0` restricted payloads or PII columns committed):

- **Excluded Records (`2`):**
  - `harbor.mooring-evidence@2026-12-14.0` (`#17`): Pre-redaction mooring evidence baseline quarantined as `excluded` metadata and explicitly superseded by `harbor.mooring-evidence@2026-12-14.1` (`synthetic: true`).
  - `property.structures-2025@2026-12-14.1` (`#13`, `gis-reg-13`): Town `structures25` was offered `2026-12-01` and declined `2026-12-02`; verified `0` files on disk. Building footprints and coastal structures are served by `property.buildings` (`#23`) and `coast.structures` (`#22`).
- **Candidate / Metadata-Only Records (`11`):**
  - `chart.archive` (`#16` — superseded 2007/2010 `13249_1.KAP` retained as non-navigational archival reference)
  - `coast.eelgrass-survey` (`#16` — controlled Town GIS shapefile pending public vector export clearance)
  - `infrastructure.asset-registry` (`#28` — operational pier utility layouts withheld pending Town Marine/DPW security clearance)
  - `operations.asset-status` (`#29` — access-controlled telemetry interface; zero internal endpoints/credentials published)
  - `property.parcel-exports` (`#13` — working WGS84 shapefile & FY26 KMZs with owner/mailing columns awaiting allowlist sanitization)
  - `survey.harbor-delivery` (`#14` — multi-gigabyte CCS delivery archive held in controlled Town GIS storage)
  - `survey.sidescan` (`#15` — ~3.8 GB sidescan GeoTIFF mosaics/swaths in controlled Town GIS storage)
  - `survey.targets` (`#15` — operational seafloor target coordinates & snippets withheld; schema metadata only)
  - `terrain.bathymetry-edited` (`#14` — `2026-04-13` 8-IFD working GeoTIFF pending steward decision)
  - `terrain.bathymetry-survey` (`#14` — `89.7` MB CCS source GeoTIFF pending public raster clearance)
  - `weather.current` (`#26` — composite runtime orchestration metadata; consumers query upstream `water.*`, `wind.*`, and `water.waves` services directly)
- **Excluded Staff GIS Register Rows (`9`):**
  - `gis-reg-13` (missing `structures25`), `gis-reg-16` (Flyers GPS KMZ), `gis-reg-17` (LynxLog CSV with holder/billing/vessel PII), `gis-reg-22` (OnlineMooring `to-review` export), `gis-reg-24` (superseded QGIS projects), `gis-reg-27` (retired QField package), `gis-reg-31` (Mooring Truth `.qgz` with broken external cloud shortcut), `gis-reg-32` (draft mooring parcelization with holder attribution), and `gis-reg-33` (unreviewed external KML/KMZ/0-byte GeoJSON).

---

## 4. Steward `needs-owner-input` Items

Seven specific decisions remain flagged for Town steward confirmation in V2 (documented in `registry/relationships/editions.json`):

1. **`oi-bathy-edited-provenance` (`#14`, `bathy`):** Pixel comparison proves `terrain.bathymetry-edited` (`120,650,393` B, 8 TIFF IFDs, `2026-04-13`) is bit-for-bit identical in Band 1 values (`0` deltas across `22,413,312` cells, checksum `16770`) to `terrain.bathymetry-survey` (`89,712,367` B, 1 IFD + `.ovr`). Steward to confirm retiring/deduplicating the working copy or designating it canonical, and public raster packaging clearance.
2. **`oi-mooring-unreviewed-and-broken` (`#17`, `mooring`):** Resolve broken external GeoPackage shortcut (`gis-reg-31`), 0-byte `Rental Mooring Fields.geojson` (`gis-reg-33`), and disposition of `to-review` mooring imports (`gis-reg-22`, `gis-reg-33`).
3. **`oi-access-ch91-redaction` (`#19`, `access`):** Confirm restriction policy for Chapter 91 spreadsheets/notes and redaction allowlist for Shared Shoreline `1127_geocoded_final.gpkg`.
4. **`oi-qgis-retired-qfield-and-ephemeral` (`#20`, `qgis`):** Re-point 3 main QGIS project layers from retired QField copies to source-tier files and remove/replace the ephemeral `hand_points` session layer.
5. **`oi-pier-relay-security-clearance` (`#28` / `#29`, `pier` / `relay`):** Confirm Marine/DPW security clearance for utility asset coordinates (`infrastructure.asset-registry`) and relay endpoint access policy (`operations.asset-status`), and sanitize MacMillan `meetingLayers()` before V2 (`#66`/`#68`).
6. **`oi-towns-staging-authorityfacts` (`#32`, `towns`):** Confirm production promotion scope for PierKeeper staging `authorityfacts` (`municipality.public-facts`).
7. **`oi-lean-mgl-id-naming` (`#9` / `#36`, `lean`):** Confirm whether V2 should rename `law.state-mgl-c90b` to `law.state-mgl-c130-52` to match `Section52.txt` (MGL c. 130 s. 52).

---

## 5. Live Provider & Fresh-User Simulation Verification

An independent verification run executed in an isolated temporary directory outside the repository checkout with **zero** consumer checkouts verified:

- **Live Public Provider Check (`2026-12-14T18:59:41Z` UTC):**
  - `GET https://api.water.noaa.gov/nwps/v1/gauges/PVHM3` -> **HTTP `200`** (`lid: "PVHM3"`, `name: "Atlantic Coast at Provincetown Harbor (IN MLLW)"`, `latitude: 42.0497`, `longitude: -70.1822`, `MLLW` vertical datum, `NAVD88` offset `5.462` ft).
  - `GET https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow` (`water.observed` / `water.forecast`) -> **HTTP `200`** (`observed.pedts: "HMIRG"`, `7,191` observed points, `observed.issuedTime: "2026-12-14T18:24:00Z"`, latest reading `validTime: "2026-12-14T18:24:00Z"`, `primary: 8.59` ft MLLW, `forecast` count `72`).
- **Permitted Static Layer Reads (SHA-256 verified against `releases/v1/index.json`):**
  - `property.parcels` (`products/parcels/data/parcel_join_sample.geojson`): SHA-256 matched; `4` valid Polygon features with `13` allowlisted fields and zero personal/owner columns.
  - `coast.shoreline` (`products/replay/data/long_point_shoreline.geojson`): SHA-256 matched; `11` LineString features across `1933`, `1994`, and `2018` survey vintages.
- **Offline Package Reads (isolated temp dir, zero consumer checkouts):**
  - `views.meeting-pack` (`products/pack/data/meeting_pack_assets.csv`): SHA-256 matched; `125` offline pack assets totaling `10,521,849` bytes.
  - `demo.wind-field` (`products/wind/data/wind-field-sample.csv`): SHA-256 matched; `72` rows across `ECMWF`, `GFS`, `HRRR`, `ICON` (`synthetic: true`).
  - `demo.workshop` (`products/design/data/workshop-examples.json`): SHA-256 matched; `15` synthetic items across `Water`, `Land`, `Services` (`synthetic: true`).

---

## 6. Consumer Repository Non-Modification Confirmation

Verified read-only at `2026-12-14T18:59:30Z` UTC (`git status -s` returned zero modified or untracked files across all local consumer checkouts):

| Repository | Local Checkout State | Inspected Baseline Revision(s) |
| --- | --- | --- |
| `Town-of-Provincetown/tools` | Clean (`0` V1 modifications; HEAD `7ed3dbe`) | `origin/prod` = `origin/main` = `bc2b4399f5ee4a7139dc5f29bbe0094745b412d3` |
| `Town-of-Provincetown/macmillan` | Clean (`0` V1 modifications; HEAD `501ac42`) | `origin/prod` = `ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`; `origin/main` = `501ac42a85657de0b0e541d6511b099fa470f9f4` |
| `Town-of-Provincetown/pierkeeper` | Clean (`0` V1 modifications; HEAD `8a530a0`) | `origin/prod` = `92738430878bd96e5052392cf13cedeaf1cc8cb3`; `origin/staging` = `2a7569be21b5dec5fd4504f2341f9935dd10979c` |
| `Town-of-Provincetown/lex` | Pre-existing `M package.json` on branch `design/structure-mode` (`0` V1 modifications; HEAD `6948878`) | `origin/main` = `ad64a35cf85c191b7bbd2e48d2b08c62689c69c5`; `origin/design/structure-mode` = `6dcd97d`; `origin/gh-pages` = `4ec9e3e` |
| `Town-of-Provincetown/design-system` | Not cloned locally (`0` V1 modifications) | `origin/main` = `a4dd5acb827db218912da8bbe1a15337b9a5d136` |

---

## 7. Refresh Instructions & Update Cadence

- **Rebuild and validate locally:**
  ```sh
  TMPDIR=/private/tmp /tmp/catalog-venv/bin/python -B -m scripts.catalog
  TMPDIR=/private/tmp /tmp/catalog-venv/bin/python -B -m scripts.catalog build --out /private/tmp/v1-build
  ```
- **Verify release integrity & checksums:**
  ```sh
  TMPDIR=/private/tmp /tmp/catalog-venv/bin/python -B -m unittest releases/v1/test_release.py -v
  shasum -a 256 -c releases/v1/checksums.sha256
  ```
- **Static & annual editions:** New data bytes or schema updates must be published as a new immutable edition (`YYYY-MM-DD.N`) with `supersedes` pointing to `2026-12-14.1`.
- **Live services:** Consumer apps poll upstream HTTPS endpoints per each service record's `update.cadence` (NOAA NWPS `PVHM3` 6–10 min, NWS `KPVC` 60 min, Open-Meteo 15 min/1 hr) and enforce `max_age_seconds` freshness limits.

---

## 8. Compatibility Notes

- **Horizontal CRS & Foot Definition (`#5`):** Local engineering and Town GIS layers use `EPSG:2249` (`US survey foot = 1200/3937 m`); MassGIS state layers use `EPSG:26986` (`metre`); GeoJSON/WGS84 interchange uses `EPSG:4326` (`[west, south, east, north]`). MacMillan `terrain.topobathy` and `flood.*` use international foot `M_TO_FT = 3.280839895` vertically (`~2.0 ppm`), while horizontal reprojection uses `EPSG:2249` US survey feet — never apply `3.280839895` horizontally.
- **Vertical Datums:** NOAA NWPS `PVHM3` reports `NAVD88` at **`5.462` ft** above `MLLW` (`1983–2001` NTDE). Legacy local constants (`4.95` ft MLW in MacMillan `terrain`/`marine`, `5.28` ft MLLW in `coords.ts`/`wind-and-tide`) are quarantined and documented in `water.station-pvhm3`.
- **Time Convention:** All catalog timestamps are UTC (`Z`). Display views convert to `America/New_York` (`EST -05:00` / `EDT -04:00`) with explicit DST spring-forward/fall-back handling.
- **Statutory ID Note:** `law.state-mgl-c90b` preserves the V1 contract logical ID while recording the true MGL c. 130 s. 52 (`Section52.txt`) statutory provenance.

---

## 9. Rollback Procedure

1. **Edition-level rollback:** Because `2026-12-14.1` records and `products/*/data/*` artifacts are immutable, any downstream consumer or V2 pin can revert to a prior edition by updating its pinned `edition` string without modifying `v1.0.0` files.
2. **Release-level rollback:** Leave the annotated tag `v1.0.0` and its GitHub Release intact as an immutable audit point; revert the offending PR on `production` or publish a superseding `v1.0.1` patch tag/release and update V2 (`#38`) pins to the verified release tag.

---

## 10. V2 Handoff & Publication Checklist

- **V2 Entry Point:** [`#38`](https://github.com/Town-of-Provincetown/data-catalog/issues/38) pins `v1.0.0` (`releases/v1/index.json` + `releases/v1/manifest.json`) as the baseline for all 30 consumer migrations (`#39`–`#67`, `#70`) and integration milestones (`#68` MacMillan, `#69` PierKeeper, `#71` V2 reconciliation).
- **Remaining Publication Actions (after Gate 1 & Gate 2):**
  1. Open PR for `#37` (`catalog/37-v1-release`), obtain `@provincetown-harbormaster` CODEOWNERS approval for `/releases/`, and merge to `production` with all 5 CI checks passing.
  2. Create annotated Git tag `v1.0.0` on the `production` merge commit and push the tag.
  3. Publish GitHub Release `v1.0.0` attaching `releases/v1/index.json`, `releases/v1/coverage.json`, `releases/v1/summary.md`, `releases/v1/checksums.sha256`, and `releases/v1/manifest.json`, then run fresh-user `gh release download v1.0.0` verification and post the release identifier to `#38`.
