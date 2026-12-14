# `parcels` (`#13`) — Parcel Editions, Assessor Joins, and Export Profiles

- **Scope**: Reconciles the 6 staff GIS register rows routed to `#13` (`gis-reg-09`, `gis-reg-12`, `gis-reg-13`, `gis-reg-20`, `gis-reg-28`, `gis-reg-29`) against the Town GIS library (`2026-12-01` baseline).

## Owned Products

| Catalog ID | Edition | Role / Dist | Status | Consumers | Notes |
| --- | --- | --- | --- | --- | --- |
| `property.parcels` | `2026-12-14.1` | `source` / `file` (`parcel_join_sample.geojson`) | `approved` | `parcels`, `built`, `access`, `qgis` | Reconciles MassGIS M242 FY26 (`2,418` `TaxPar` polygons, verified `EPSG:26986`) and Town `parcels20.shp` (`2,383` polygons, `EPSG:2249`) |
| `property.assessments` | `2026-12-14.1` | `source` / `file` (`assessments_join_sample.csv`) | `approved` | `parcels`, `built` | Non-PII FY26 `M242Assess` (`4,984` rows across `2,371` unique `LOC_ID`s, `569` multi-account condo/parcel groups) |
| `property.addresses` | `2026-12-14.1` | `derived` / `file` (`addresses_sample.csv`) | `approved` | `parcels` | Situs address fields (`ADDRESS`, `SITE_ADDR`, `ADDR_NUM`, `FULL_STR`); documents why joins must key on `LOC_ID` |
| `property.parcel-exports` | `2026-12-14.1` | `export` / `metadata` | `candidate` | `parcels` | Working WGS84 shapefile (`2,418` polygons, `EPSG:4326`) and 3 Google Earth KMZ exports (`gis-reg-20`, `28`, `29`) |
| `property.structures-2025` | `2026-12-14.1` | `source` / `metadata` | `excluded` | `parcels` | Explicitly documents `gis-reg-13` (`structures25`) as declined/not acquired (`0` files in source holdings) |

## Source Reconciliation & Empirical Findings

1. **MassGIS M242 FY26 (`gis-reg-09`) CRS Discrepancy**:
   - The staff register listed `EPSG:2249`, whereas all M242 shapefile `.prj` sidecars (`M242TaxPar_CY26_FY26`, `M242OthLeg_CY26_FY26`, `M242Misc_CY26_FY26`) verify as **`EPSG:26986`** (`NAD83 / Massachusetts Mainland`, units `metre`).
   - Counts: `2,418` `TaxPar` polygons (`FEE`: `2,369`, `WATER`: `25`, `PRIV_ROW`: `20`, `TAX`: `3`, `ROW`: `1`), `190` `OthLeg` polygons, `0` `Misc` polygons, `4,984` `M242Assess` rows, `610` `M242UC_LUT` rows, `16` `M242_LUT` rows.
2. **Town Parcels 2025 (`gis-reg-12`, `parcels20.shp`)**:
   - `2,383` polygons in **`EPSG:2249`** (`US survey foot`), updated `2025-05-19`, received `2026-12-01` (with an identical SHA-256 copy in the Chapter 91 working folder).
   - Contains `PID`, `MAPBASE`, `ADDRESS`, `STRNUM`, `STRNAME`, `KEY`, `LOC_ID`, `F_LOC_ID`, `SQ_FT` — **no owner or valuation fields**.
   - `11` polygons have blank `LOC_ID` and blank `ADDRESS`; `2,372` have unique non-blank `LOC_ID`s; `2,367` unique `ADDRESS` strings (5 addresses repeat across distinct parcels).
3. **`LOC_ID` Cross-Source & Assessor Join Semantics**:
   - Town `parcels20` (`2,372` unique `LOC_ID`s) vs MassGIS `M242TaxPar` (`2,418` unique `LOC_ID`s): **`2,357` shared**, **`15` only in `parcels20`**, **`61` only in `M242TaxPar`**.
   - `M242TaxPar` (`2,418` unique `LOC_ID`s) vs `M242Assess` (`4,984` rows / `2,371` unique `LOC_ID`s): **`569` multi-account `LOC_ID`s** (condominiums/multi-account lots, up to `84` accounts on one `LOC_ID`), **`60` `TaxPar` `LOC_ID`s without an assessor row** (primarily `PRIV_ROW` / `WATER` / `ROW`), **`13` non-blank `Assess` `LOC_ID`s without a `TaxPar` polygon**, and **`25` `Assess` rows with blank `LOC_ID`**.
   - Multiple buildings in `property.buildings` (`#23`) can share one `LOC_ID` (e.g., `M_308026_866032`), so downstream valuation aggregations must deduplicate by `LOC_ID` and never join by street address alone.
4. **Working WGS84 & KMZ Exports (`gis-reg-20`, `gis-reg-28`, `gis-reg-29`)**:
   - `Provincetown_Parcels_FY26_WGS84.shp` (`2,418` polygons, `EPSG:4326`) pre-joins `M242Assess` with `N_ACCTS` condo rollup, `BLDG_VAL`/`TOTAL_VAL` sums, and personal owner columns; held as `candidate` metadata until owner/mailing columns are stripped for public redistribution.
   - `TOWN_Parcels_2025_WGS84.kmz` (`439,018` bytes) exports only `ADDRESS`, `JWS_TYPE`, `LOC_ID`, `MAPBASE`, `PID` (no owner fields), while the two MassGIS FY26 KMZs (`1,193,259` and `774,787` bytes) include assessor popup HTML requiring privacy review before public promotion.
5. **Missing `structures25` (`gis-reg-13`)**:
   - Town `structures25` was offered `2026-12-01` and declined `2026-12-02`; `0` structure files exist in Town source holdings. Recorded explicitly under `property.structures-2025` (`status: "excluded"`, `distribution.kind: "metadata"`). Building footprints and coastal structures are owned by `built` (`property.buildings`) and `terrain` (`coast.structures`).
