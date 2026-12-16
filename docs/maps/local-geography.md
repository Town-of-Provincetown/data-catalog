# Provincetown Local Geography Map Builders (V5.2)

This document describes the reproducible local-geography builders, geographic
standards, rights and privacy guardrails, parity checks, and hosted delivery
artifacts for `Town-of-Provincetown/data-catalog` Milestone V5.2 (`#197`–`#201`).

## Shared Engineering Standards

- **Coordinate Reference Systems & Precision**:
  - Massachusetts State Plane Mainland US Survey Feet (`EPSG:2249`) is the
    canonical local working projection (`E0 = 1013485.78 ftUS`,
    `N0 = 2846356.57 ftUS`, Town World `X = E - E0`, `Z = -(N - N0)`).
  - All horizontal conversions between `EPSG:26986`, `EPSG:2249`, and `EPSG:4326`
    use `pyproj.Transformer.from_crs(..., always_xy=True)` backed by the verified
    NOAA NAD83/HPGN grid shift file (`us_noaa_nehpgn.tif`, SHA-256
    `e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d`) staged
    outside Git in `PROJ_USER_WRITABLE_DIRECTORY`.
  - Horizontal coordinates never use the international foot factor (`3.280839895`
    ft/m), which would introduce a `6.043 ft` horizontal shift at MacMillan Pier.
    Projected `EPSG:2249` numeric grids declare `"units": "ftUS"`.
- **Vertical Datum Policy**:
  - Published elevation, topobathymetry, and harbor depth layers are stored
    natively in `NAVD88` (epoch `1988`, positive up).
  - Official tidal conversions adopt the benchmark-verified NOAA NWPS `PVHM3`
    offset (`5.462 ft` NAVD88 above MLLW; `5.134 ft` NAVD88 above MLW).
  - The legacy unverified `4.95 ft` MLW pier sonar offset (`5.28 ft` MLLW) is
    explicitly quarantined and never silently applied town-wide.
- **Packaging & Dependencies**:
  - All builders use Python 3.12 standard library plus the pinned catalog
    dependencies (`jsonschema`, `pyproj`, `shapely`, `numpy`, `rfc3339-validator`)
    and `maps.server.pmtiles` (`build_pmtiles_v3`).
  - Large binary `.pmtiles` archives and `.bin` grids are written to `--out-dir`
    outside Git and staged/published to Railway Object Storage (`map-published`,
    served via `https://maps-delivery-production.up.railway.app`); only small
    UTF-8 manifests, QA/parity reports, GeoJSON references, and compact preview
    rasters live in Git.
  - All manifests conform to `maps/schema/v1/manifest.schema.json` and pass
    `python3 -B -m maps.validate <manifest> --catalog-root .`.

---

## `#197` — Provincetown Buildings, Addresses & Parcel Links (`maps/builders/buildings/`)

### Approved Catalog Parents & Live Public Upstreams

- **V1 Catalog Parents** (all `status: "approved"`, `rights.access: "public"`,
  `rights.redistribution: "permitted"`):
  - `property.buildings@2026-12-14.1`
  - `property.parcels@2026-12-14.1`
  - `property.addresses@2026-12-14.1`
  - `property.landmarks@2026-12-14.1`
- **Live Public Endpoints (`--mode live`)**:
  - MassGIS Building Structures (`Building_Structures/FeatureServer/0`,
    `TOWN_ID=242`, `outSR=2249`, `3,300` footprints)
  - MassGIS L3 Tax Parcels (`Massachusetts_Property_Tax_Parcels/FeatureServer/0`,
    `TOWN_ID=242`, `outSR=2249`, queried with a strict public `outFields`
    allowlist that never requests personal contact, mailing, or deed columns)
  - MassGIS Master Address Points (`MassGIS_Master_Address_Points/FeatureServer/0`,
    `GEOGRAPHIC_TOWN_ID=242`, joining `CENTROID_ID` to parcel `LOC_ID`)
- **Offline Reproduction (`--mode offline`)**:
  - Runs with zero network calls from approved V1 catalog files
    (`products/built/data/buildings_sample.geojson`,
    `products/built/data/landmarks.geojson`,
    `products/parcels/data/parcel_join_sample.geojson`,
    `products/parcels/data/addresses_sample.csv`, and
    `products/parcels/data/assessments_join_sample.csv`).

### Strict Privacy Allowlist & Excluded Sources

- **Public Field Allowlist**: Only approved non-personal building and parcel
  fields are emitted (`id`, `struct_id`, `neighborhood`, `loc_id`, `addr`,
  `use_code`, `use_desc`, `zoning`, `year_built`, `stories`, `style`, `bldg_val`,
  `total_val`, `ground_navd88_ft`, `ground_min_ft`, `eave_ft`, `ridge_ft`,
  `roof_type`, `area_sq_ft`, `is_landmark`, `landmark_id`, `landmark_name`,
  `condo_units`, `shared_parcel_count`). `local.buildings` declares
  `contains_elevation_or_depth: true` with `vertical_datum: NAVD88` (`1988`,
  `ft`, positive up) for landmark ground elevations (`ground_navd88_ft`,
  `ground_min_ft`), while `eave_ft` and `ridge_ft` are relative building
  heights above ground.
- **Excluded Personal & Restricted Data**:
  - Personal taxpayer names, mailing addresses, care-of lines, sale dates/prices,
    deed book/page references, telephone numbers, personal email addresses, and
    Social Security or tax identifiers are never requested from upstream APIs and
    are actively stripped at the ingestion and serialization boundaries.
  - Restricted `property.parcel-exports@2026-12-14.1` (working shapefiles/KMZs
    retaining personal mailing popups) and excluded
    `property.structures-2025@2026-12-14.1` (`0` files in Town holdings) are
    strictly excluded from all builder inputs and manifests.

### Parcel Join, Condo, Shared-Parcel & Unmatched Rules

1. **Spatial Join on `LOC_ID` (Never Street Address Alone)**:
   - Each building footprint is spatially joined in `EPSG:2249` via `STRtree`
     to the aggregated parcel polygon with maximum intersection area strictly
     exceeding `10%` of the footprint area (`inter_area > 0.10 * poly.area`).
   - Interior polygon holes (courtyards/lightwells) are preserved through both
     GeoJSON output and MVT v2.1 encoding (CW exterior / CCW interior winding in
     Y-down tile pixel coordinates).
2. **Condominium Multi-Account Parcels** (e.g., `M_308090_866752`, `25 Tremont St`,
   `use_code: "1020"`, `13` accounts):
   - Multi-account condo rows sharing a `LOC_ID` are aggregated without
     overwriting sibling records. The building base street address is normalized
     from `ADDR_NUM` and `FULL_STR` (`25 Tremont St`), while unit-level situs
     addresses remain searchable in `address_lookup.json` linked to the same
     `LOC_ID` and `STRUCT_ID`.
   - Consistent with the MacMillan pipeline (`build_buildings_roads.py`),
     `bldg_val` and `total_val` are summed across condo accounts on the parcel
     (note: the V1 prose summary referenced `max` for `total_val`, whereas the
     implemented MacMillan rollup sums both fields across accounts).
3. **Shared Parcels with Multiple Structures** (e.g., `M_308026_866032`,
   `1 Commercial St`, `308006_866051` and `308036_866042`; MacMillan baseline
   max `26` structures on `M_311915_868911`, while live FY2026 MassGIS L3 Tax
   Parcels also resolves exempt super-parcel `M_306857_868493` with `41`
   structures per `parity_report.json`):
   - Every building keeps its own globally unique MassGIS `STRUCT_ID`
     (`^\d{6}_\d{6}$`), while sibling structures on the same parcel receive
     identical parcel `total_val` and `shared_parcel_count` so downstream tools
     can deduplicate valuation cleanly by `loc_id`.
4. **Unmatched Footprints** (e.g., `308302_866766`; `51` MacMillan baseline
   structures, reduced to `6` unmatched structures under live FY2026 MassGIS L3
   parcel boundaries):
   - Structures outside parcel overlap thresholds are never dropped; they remain
     in all outputs with explicit JSON `null` for `loc_id`.
5. **Address Lookup & Disambiguation**:
   - `lookup_address(query, index)` and `normalize_address_query(query)`
     normalize case, `#` unit markers, street suffixes immediately preceding
     secondary unit designators (`Unit`, `Apt`, `Ste`, `Suite`, `Bldg`, `Fl`,
     `Lot`), multi-word suffixes (`Street Extension` to `St Ext`), and `Wy` to
     `Way` (for example, `"15 Mechanic St Unit 1"` matches `"15 Mechanic Street
     Unit 1"` and `"160 Bradford St Ext Unit 1"` matches `"160 Bradford Street
     Extension Unit 1"`, while preserving street names such as `"Court St"` and
     `"Ships Way Rd"`). Lookups resolve `"260 Commercial St"` to Town Hall
     (`struct_id: "308638_867600"`, `loc_id: "M_308646_867600"`), disambiguate
     duplicate street addresses across distinct parcels via non-empty `loc_id`,
     and return `[]` for empty, nonexistent, or script/HTML-injected queries.

### MacMillan Parity & Verification

- **Count Reconciliation**: `3,300` raw MassGIS structures = `3,282` MacMillan
  neighborhood buildings (`west_end`, `center`, `east_end`, `upland`, `seashore`)
  + `11` hero landmarks + `7` MacMillan Pier hero zone structures.
- **Control-Point Alignment**: Town Hall (`308638_867600`), Pilgrim Monument
  (`308548_867703`), Long Point Light (`310240_865610`), and Provincetown
  Municipal Airport (`306180_870322`) footprint centroids align within `150 ft`
  of `standards/reference/control-points.json`.
- **Hosted Delivery Artifacts**:
  - `editions/local.buildings/<edition>/buildings.pmtiles` (MVT v2.1, `z12`–`z16`,
    layer `buildings`)
  - `editions/local.address-index/<edition>/address-lookup.json` (manifest
    `encoding: "json"`, a structured lookup index payload rather than an RFC
    7946 GeoJSON `FeatureCollection` for browser resolver consumers)
- **Known Limitations**:
  - Parcel and assessor attributes reflect the MassGIS FY2026 standardized
    release; minor differences between Town parcel boundaries and MassGIS L3
    parcels (`15` Town-only / `61` MassGIS-only `LOC_ID`s) remain documented in
    `inventory/parcels/`.
  - Offline builds operate on the V1 catalog sample subset (`5` buildings plus
    `11` landmarks) for deterministic zero-network CI verification; full
    town-wide tiles require `--mode live`.

### CLI Usage

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m maps.builders.buildings \
  --mode live \
  --out-dir /tmp/ptown-buildings-out \
  --cache-dir /tmp/ptown-buildings-cache
```
