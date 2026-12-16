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

---

## `#199` — Elevation, Topobathymetry & Harbor Depth Derivatives (`maps/builders/elevation/`)

### Approved Catalog Parents & Cleared Sources

- **V1 Catalog Parents** (all `status: "approved"`, `rights.access: "public"`,
  `rights.redistribution: "permitted"`):
  - `terrain.elevation@2026-12-14.1` (USGS 3DEP 1m bare-earth LiDAR,
    `MA_CentralEastern_2021_B21`, 7 tiles, `EPSG:26919`, `NAVD88`)
  - `terrain.topobathy@2026-12-14.1` (fused USGS 3DEP 1m + NOAA NCEI CUDEM
    2021v1 + cleared MacMillan Pier 6-ft bathymetry crop derivative,
    `products/terrain/data/lod_tiles.csv`)
  - `marine.harbor-depth@2026-12-14.1` (`harbor_bathy.bin`, `256x256` Int16 LE,
    `70.3125 ftUS`, `scale=0.02 ft`, `nodata=-32768`, `NAVD88`, approved range
    `[-155.22, +96.40] ft NAVD88`)
- **Strict Exclusion of Restricted CCS Originals**:
  - Restricted original Center for Coastal Studies survey archives
    (`terrain.bathymetry-survey@2026-12-14.1`,
    `terrain.bathymetry-edited@2026-12-14.1`,
    `survey.harbor-delivery@2026-12-14.1`,
    `survey.sidescan@2026-12-14.1`, and
    `survey.targets@2026-12-14.1`) are strictly excluded from all public builds,
    manifests, QA artifacts, and hosted storage.
  - Only the cleared MacMillan derivative products (`terrain.topobathy` and
    `marine.harbor-depth`) and public federal endpoints (USGS 3DEP ImageServer
    and NOAA NCEI `DEM_all` ImageServer) are used.

### Encodings, Vertical Datum & Nodata Contract

1. **Terrarium RGB PNG PMTiles (`terrain.topobathy-terrarium`, `z10`–`z14`)**:
   - Composites cleared multi-resolution topobathymetry (`LOD0` -> `harbor_bathy`
     `400 ft` -> `LOD1` `500 ft` -> `LOD2` `500 ft`) bottom-up via `C^1`
     raised-cosine edge feathering inside `MultiResTopobathySampler`, then fuses
     live public `10.0 ft` USGS 3DEP 1m bare-earth GeoTIFFs (`4x4` `EPSG:2249`
     tiles from `3DEPElevation/ImageServer/exportImage`) smoothly over dry land
     (`[-0.5, +2.0] / [-1.5, +1.5] ft` Hermite intertidal ramp) with `0.000 ft`
     alteration to submerged seabed or the cleared CCS pier crop.
   - Encodes `NAVD88` meters positive up using the standard Terrarium formula
     `elev_m = (R * 256 + G + B / 256) - 32768.0` (`units: "m"`,
     `vertical_datum: NAVD88/1988/m/up`, `nodata: -32768`).
   - Packaged as PMTiles v3 with `TileType.PNG`, `tile_compression=NONE`, and
     `internal_compression=GZIP`.
   - Out-of-coverage offshore cells encode strictly as `(0, 0, 0)` (`-32768.0 m`)
     and never substitute `0.0 m`.
2. **Horn Shaded Relief RGBA PNG PMTiles (`terrain.topobathy-hillshade`, `z10`–`z14`)**:
   - Vectorized `numpy.gradient` Horn hillshade (`azimuth 315°`, `altitude 45°`)
     rendered over a `1-pixel` halo (`258x258` cropped to `256x256`) so tile
     borders use true central differences, with coastal hypsometric and
     bathymetric tinting; `alpha = 0` marks out-of-coverage nodata cleanly.
   - A compact `relief_preview.png` (`<= 30 KiB`) is checked in under
     `maps/builders/elevation/` for deterministic offline verification.
3. **Harbor Depth Int16 Numeric Grid (`marine.harbor-depth`, `harbor_bathy.bin`)**:
   - `256x256` cell-centered little-endian signed Int16 grid (`131,072 B`) in
     `EPSG:2249` (`grid.units: "ftUS"`, `cell_size: 70.3125`,
     `origin_x: 1003485.78`, `origin_y: 2850356.57`, `row_order: north_to_south`,
     `scale: 0.02`, `offset: 0.0`, `nodata: -32768`, `NAVD88 ft positive up`).
   - Canonical decoder `maps.builders.elevation.decode_int16_grid()` converts
     every raw `-32768` cell strictly to `NaN` BEFORE scaling so `-32768` never
     produces `-655.36 ft` or `0.0 ft`.

### Vertical Datum Quarantine & QA Verification

- **Quarantined Legacy Offset**: The legacy unverified `4.95 ft` MLW pier sonar
  offset used in historical pier drawings is explicitly quarantined and never
  extrapolated town-wide. Official tidal conversions must apply the benchmark
  NOAA NWPS `PVHM3` offset (`5.462 ft` NAVD88 above MLLW; `5.134 ft` NAVD88
  above MLW).
- **Control-Point & Seabed QA (`maps/builders/elevation/qa_report.json`)**:
  - Direct pixel readback from the rendered `z14` `topobathy-terrarium.pmtiles`
    (`sample_terrarium_pmtiles_point()`, `sample_source: "terrarium_pmtiles_z14_pixel"`)
    at all four land control points (`town_hall` `8.60 ft` / `+0.00 ft`,
    `long_point_light` `5.05 ft` / `+0.09 ft`, `kpvc_airport` `6.65 ft` /
    `+0.19 ft`, `pilgrim_monument` `90.06 ft` / `+0.11 ft`) aligns within
    `<= 0.19 ft` of `standards/reference/control-points.json` (tolerance
    `<= 1.5 ft`). Live USGS 3DEP `identify` point values are recorded strictly
    as an informational cross-check column and never substituted for rendered
    tile elevations.
  - Harbor seabed grid reproduces exact `[-155.22, +96.40] ft NAVD88` range
    (`0` nodata cells) and matches live NOAA NCEI CUDEM `DEM_all` at harbor
    channel buoys `G3`, `R4`, and `G1` within `<= 0.14 ft`, with `1.77 ft`
    refinement at MacMillan Pier T-Head from the cleared CCS 6-ft pier crop.
  - Adjacent LOD1 (`17` edges) and LOD2 (`22` edges) tile boundaries measure
    `0.0000 ft` max step; `C^1` feathered rendered transition seams across all
    `11` multi-resolution boundaries (`3,800` 1-ft step samples across `LOD2`,
    `LOD1`, and `harbor_bathy` perimeters) measure `1.339 ft` max step (`0`
    points `> 5.0 ft`); `z14` Terrarium tile-edge quantization residual stays
    within `0.0064 ft`; overall `max_seam_step_ft` (`1.77 ft`) stays well within
    the `5.0 ft` tolerance.
- **Navigation Warning & Known Limitations**:
  - **Not for navigation.** Use official NOAA Electronic Navigational Charts
    (ENCs) and USCG Local Notice to Mariners for marine navigation.
  - Dynamic shoal migration near Long Point and Wood End after the 2021v1 CUDEM
    and 2021 3DEP surveys is not reflected in static derivatives.

### CLI Usage

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m maps.builders.elevation \
  --mode live \
  --source-dir <path-to-macmillan-public-data> \
  --cache-dir /tmp/ptown-elevation-cache \
  --out-dir /tmp/ptown-elevation-out
```

---

## `#198` — Roads, Paths, Pier Geometry & Coastal Structures (`maps/builders/roads_pier/`)

### Approved Catalog Parents & Public Upstreams

- **V1 Catalog Parents** (all `status: "approved"`, `rights.access: "public"`,
  `rights.redistribution: "permitted"`):
  - `infrastructure.roads@2026-12-14.1` (MassDOT `MassDOTRoads_gdb/FeatureServer/0`,
    `CITY=242`, plus OpenStreetMap Province Lands trails and KPVC Runway 07/25)
  - `infrastructure.pier@2026-12-14.1` (`products/pier/data/pier_reference.geojson`,
    `93` cleared public engineering features: `14` decks/floats/buildings, `70`
    bent centerlines, and `9` BCE 2018 control points `ctrl_A` through `ctrl_I`)
  - `coast.structures@2026-12-14.1` (`products/terrain/data/coastal_structures.geojson`,
    `6` coastal structures: `west_end_breakwater`, `long_point_dike`,
    `fishermans_wharf`, `flyers_boatyard`, `harbor_breakwater`, `coast_guard_pier`)
- **Live & Offline Modes**:
  - `--mode live` fetches live MassDOT Roads (`CITY=242`), MassGIS
    `Massachusetts_Municipalities_Hosted` (`TOWN_ID=242`), and OpenStreetMap
    trails/runways via `overpass.openstreetmap.fr` (with fallback to
    `overpass-api.de` and MassGIS `Bike_Trails`), combined with the approved local
    pier and coastal structure GeoJSON files.
  - `--mode offline` reproduces the byte-identical MVT v2.1 PMTiles v3 archive
    with zero network calls from approved local catalog files and checked-in
    `maps/builders/roads_pier/roads_pier.geojson`.
- **Combined Attribution**: `MassDOT · MassGIS · OpenStreetMap contributors (ODbL) · Town of Provincetown Marine Department`.

### Strict Exclusion of Private Infrastructure & Operational Telemetry

- Restricted catalog records `infrastructure.asset-registry@2026-12-14.1` (`22`
  pier utility assets across electrical, water, sewer, ice, and mechanical
  systems) and `operations.asset-status@2026-12-14.1` (live pier telemetry relay)
  are strictly excluded from all `#198` builders, GeoJSON outputs, PMTiles
  layers, and manifests.
- Private marina floats (`west_float_1w` through `west_float_10w`), private
  parcel structures (`deck_mac16_wharf`), private licensee names, and any SCADA
  or sensor identifiers are filtered at ingestion.
- Unnamed road and trail segments serialize strictly as JSON `null` for `name`
  and never emit literal `"undefined"`, `"null"`, `"nan"`, or `"none"` labels.

### Count Parity, Control-Point Residuals & Label Deduplication

- **Exact Count Reconciliation (`maps/builders/roads_pier/roads_summary.json`)**:
  - **`785`** road, trail, and runway segments (`324,108.5 ft` / `61.384 mi`,
    `177` one-way segments): `453` `local`, `159` `arterial`, `79` `commercial`,
    `38` `route6`, `49` `trail`, and `7` `runway` (exact match with MacMillan).
  - **`70`** as-built MacMillan Pier bent centerlines (`93` public pier features
    total).
  - **`6`** coastal structures (`2` breakwaters, `1` dike, `1` wharf, `1`
    boatyard, `1` USCG pier).
- **Control-Point Residuals (`maps/builders/roads_pier/residual_report.json`)**:
  - `EPSG:2249 <-> EPSG:4326` round-trip with dynamically verified
    `us_noaa_nehpgn.tif` (`proj_grid_active: true`, inspected via active PROJ
    pipeline / `pyproj.transformer.TransformerGroup`; `--mode live` and
    `--update-checked-in` fail loudly if the grid is inactive or tolerances
    fail): `RMSE = 0.000112 ftUS`, max error `0.000183 ftUS` (`<= 0.001 ftUS`
    tolerance) and `5.312e-10 deg` (`<= 1e-7 deg`).
  - BCE 2018 Pier Control Network (`ctrl_A`–`ctrl_I`): `RMSE = 0.0128 ft`, max
    error `0.0172 ft` (`<= 0.05 ft` tolerance).
  - MacMillan Pier vertex alignment: `9.43 ft` to `macmillan_pier_origin` (`<= 15 ft`
    tolerance) and `24.52 ft` to `macmillan_pier_t_head` (`<= 50 ft` tolerance).
  - Commercial St nearest centerline vertex lies `142.23 ft` from Town Hall.
- **Zoom-Gated Label Deduplication (`maps/builders/roads_pier/label_dedup_config.json`)**:
  - Multi-layer MVT PMTiles (`z11`–`z17`, layers `roads`, `trails`, `pier`,
    `coastal_structures`) pairs with regional Protomaps New England tiles:
    regional street labels suppress at `z13+` (`regional_road_labels_maxzoom:
    13` / `local_road_labels_minzoom: 13`, MapLibre exclusive `maxzoom`), while
    `local.roads-pier` activates Route 6 at `z11`, Commercial St and arterials
    at `z13`, trails and coastal structures (`local-coastal-structures-label`)
    at `z14`, and local streets plus public pier structures (`local-pier-label`)
    at `z15`, enforcing `"text-allow-overlap": false`,
    `"text-ignore-placement": false`, and `symbol-spacing >= 260 px` across line
    layers so segmented streets (`79` Commercial St segments, `38` Route 6
    segments) do not duplicate labels.
- **Hosted Delivery Artifact**:
  - `editions/local.roads-pier/<edition>/roads-pier.pmtiles` (MVT v2.1,
    `z11`–`z17`, `443,968 B`, `4` layers).
- **Known Limitations**:
  - MassDOT and OSM road centerlines carry typical `+/- 10 ft` positional
    accuracy and are not survey-grade right-of-way monuments.
  - Roads, trails, and pier reference geometry are planimetric in `#198`, while
    the `6` `coastal_structures` features carry USGS 3DEP crest/toe elevation
    attributes (`elev_min_navd88_ft`, `elev_median_navd88_ft`,
    `elev_max_navd88_ft`), declared via `contains_elevation_or_depth: true`,
    `vertical_datum: NAVD88` (`1988`, `ft`, positive up), and all `21` emitted
    fields in `manifest.json` `rights.fields`. Legacy unverified `4.95 ft` MLW
    pier drawing offsets remain quarantined (official tidal conversion uses NOAA
    NWPS `PVHM3` `5.462 ft` NAVD88 above MLLW).

### CLI Usage

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m maps.builders.roads_pier \
  --mode live \
  --out-dir /tmp/ptown-roads-pier-out \
  --cache-dir /tmp/ptown-roads-pier-cache
```

---

## `#201` — Navigation Aids, Marine Features, Eelgrass & Historical Shorelines (`maps/builders/marine/`)

### Approved Catalog Parents & Public Upstreams

- **V1 Catalog Parents** (all `status: "approved"`, `rights.access: "public"`,
  `rights.redistribution: "permitted"`):
  - `marine.navigation@2026-12-14.1` (`products/marine/data/nav_aids.geojson`,
    exact `10` verified USCG Light List Vol. 1 aids LLNR `13125`–`13165`,
    including `13140` `long_point_light` and `13135` `wood_end_light`)
  - `coast.eelgrass-state@2026-12-14.1` (MassDEP statewide `Eelgrass_Pub3`
    FeatureServer/0, vintage `2022`)
  - `coast.shoreline@2026-12-14.1` (`products/replay/data/long_point_shoreline.geojson`,
    `11` segments across three distinct historical epochs `{1933, 1994, 2018}`)
- **Live Verification & Cross-Checks (`--mode live`)**:
  - Cross-checks all `10` USCG navigation aids against live NOAA ENC Direct
    Harbour MapServer (`enc_harbour/MapServer` Layers `1`, `6`, `11` — zero auth)
    and `standards/reference/control-points.json` (`long_point_light` delta
    `0.0131 ft` vs control point; `6.4 ft` vs live NOAA ENC `US5MA1LQ.000`).
  - Fetches live MassDEP `Eelgrass_Pub3` polygons in `EPSG:2249`, clips to the
    Provincetown Harbor domain (`X[-10500, 8500]`, `Z[-4500, 14500]`), filters
    polygons `>= 40,000 sq ft`, applies `14 ft` topology-preserving
    simplification and `shapely.make_valid`, yielding `4` OGC-valid closed
    polygons totaling **`592.48 acres`** (`-0.37 ac` vs `592.85 ac` baseline).
  - Cross-checks live MassCZM Shoreline Change Layer 12 (`objectIds`
    `66,67,124,130,182,187`) confirming `{1933, 1994, 2018}` epochs across Cape
    Cod Bay and Outer Cape exposed segments.
  - `manifest.json` declares `contains_elevation_or_depth: true`,
    `vertical_datum: NAVD88` (`1988`, `ft`, positive up) for `nav_aids`
    reference elevations (`focal_navd88_ft`, `seabed_navd88_ft`), and all `21`
    emitted fields in `rights.fields`. `qa_report.json` computes
    `zero_moorings`, `zero_synthetic_or_simulated`, `all_polygons_valid`,
    `not_for_navigation`, and active `proj_grid` (`us_noaa_nehpgn.tif`,
    enforced in `--mode live`) dynamically from emitted features.
- **Offline Reproduction (`--mode offline`)**:
  - Reproduces the byte-identical MVT v2.1 PMTiles v3 archive (`58,437 B`) with
    zero network calls from `products/marine/data/nav_aids.geojson`,
    `products/replay/data/long_point_shoreline.geojson`, and checked-in
    `maps/builders/marine/eelgrass.geojson`.

### Strict Exclusions, Navigation Warning & Historical Epoch Labeling

- **Excluded Sources & Features**:
  - Restricted local acoustic eelgrass survey `coast.eelgrass-survey@2026-12-14.1`
    is strictly excluded from all `#201` builds, manifests, and GeoJSON outputs.
  - Deferred operational mooring records (`harbor.mooring-evidence@2026-12-14.0`,
    synthetic `harbor.mooring-evidence@2026-12-14.1`, synthetic
    `harbor.field-design@2026-12-14.1`), procedural MacMillan moorings, and any
    synthetic or simulated navigation aids (boolean or string truthy
    `synthetic`/`simulated` flags, `data_kind` in `{"simulation", "synthetic"}`,
    or free-text `"simulated"`/`"synthetic"`/`"simulation"` tokens in feature
    IDs, names, kinds, or sources) are strictly excluded from operational layers.
- **Navigation & Historical Planning Warnings**:
  - **Not for navigation.** Use official NOAA Electronic Navigational Charts
    (ENCs) and USCG Local Notice to Mariners for marine navigation.
  - Every historical shoreline feature preserves its distinct `survey_year`
    (`1933`: `5` segments, `1994`: `3` segments, `2018`: `3` segments), explicit
    `datum_indicator` (`1933` topographic HWM, `1994` photo-interpreted HWM,
    `2018` LiDAR-derived MHW), and strict boolean `planning_only: true` so
    historical epochs are never merged into an unlabeled current shoreline.
- **Hosted Delivery Artifact**:
  - `editions/marine.local-features/<edition>/marine.pmtiles` (MVT v2.1,
    `z10`–`z16`, `58,437 B`, layers `nav_aids`, `eelgrass`,
    `historical_shorelines`).

### CLI Usage

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m maps.builders.marine \
  --mode live \
  --out-dir /tmp/ptown-marine-out \
  --cache-dir /tmp/ptown-marine-cache
```

---

## `#200` — Global Satellite & MassGIS Aerial Imagery (`maps/builders/imagery/`)

### Direct-Access Policy & Approved Catalog Parents

- **Zero Railway Hosting / Zero Mirroring**: Both approved V1 catalog parents
  enforce `rights.redistribution: "prohibited"`. Every `#200` asset strictly
  declares `delivery_mode: "direct"`, `rights.access: "public"`,
  `rights.redistribution: "prohibited"`, `crs: "EPSG:3857"`,
  `tile_scheme: "wmts_zyx"`, `quantity: "imagery"`, and `units: "unitless"`.
  Zero imagery tile bytes are ever cached server-side, committed to Git, or
  uploaded to Railway Object Storage (`map-published`).
- **Excluded Sources**: Third-party street/imagery sources without public direct
  display approval (including `basemap.street@2026-12-14.1`, which is
  `access: "reference-only"`) are strictly excluded.
- **Provider Matrix (`maps/builders/imagery/manifest.json` & `imagery_policy.json`)**:

| Asset ID | Catalog Parent | Zooms | Bounds (`EPSG:4326`) | Vintage | Attribution & Permitted Caching |
|---|---|---|---|---|---|
| `imagery.satellite-gibs-bluemarble` | `imagery.satellite@2026-12-14.1` | `z0`–`z8` | `[-180.0, -85.051129, 180.0, 85.051129]` | `2024` | `NASA Blue Marble (GIBS)` — browser HTTP cache only (`max-age=259200`), zero mirroring |
| `imagery.satellite-eox-s2cloudless` | `imagery.satellite@2026-12-14.1` | `z7`–`z13` | `[-180.0, -85.051129, 180.0, 85.051129]` | `2024` | `EOxCloudless by EOX IT Services GmbH (CC BY 4.0) / EOX::Maps` — browser HTTP cache only (`max-age=604800`), no bulk redistribution |
| `imagery.aerial-massgis-2023` | `imagery.aerial@2026-12-14.1` | `z14`–`z18` | `[-70.2585, 42.023, -70.1393, 42.0902]` | `2023-04` | `MassGIS Spring 2023 Statewide Orthoimagery · Commonwealth of Massachusetts EOEA / MassGIS` — browser HTTP cache only (`max-age=3600`), never hosted in Town storage |

### Coverage Transitions, Landmark Alignment & Live Verification

- **Continuous Zoom & Offshore Boundary Transitions**:
  - `z0`–`z6` (`z4` verified live `200 OK`, `11,562 B`, `image/jpeg`, `ACAO: *`): NASA GIBS Blue Marble.
  - `z7`–`z13` (`z10` verified live `200 OK`, `4,727 B`, `image/jpeg`, `ACAO` echoed): EOX Sentinel-2 Cloudless.
  - `z14`–`z18` inside `[-70.2585, 42.023, -70.1393, 42.0902]` (`z15` `18,643 B` and `z17` `12,847 B` verified live `200 OK`, JPEG payload, `ACAO` echoed): MassGIS Spring 2023 orthophotos.
  - `z14`–`z18` offshore outside MassGIS bounds (`-69.5, 42.0` at `z15` verified live HTTP `404`): seamlessly falls back to underlying EOX / NASA GIBS satellite tiles (`resolve_imagery_source` returns `imagery.satellite-eox-s2cloudless` with `overzoom: true`).
- **Waterfront Landmark Containment**: `macmillan_pier_t_head` (`[-70.181316187, 42.049564029]`), `long_point_light` (`[-70.168635798, 42.033131536]`), and `pilgrim_monument` (`[-70.188667588, 42.052213062]`) all lie strictly inside MassGIS 2023 bounds, and both global satellite layers strictly enclose MassGIS bounds.
- **Static Water-Plane Caveat**: MassGIS Spring 2023 orthoimagery captures a single baked-in water level (`~+4.35 ft NAVD88`). It is classified strictly as `quantity: "imagery"` and must never be used as a tide gauge or water-level measurement.

### Cross-Milestone Preview Fallback Contract (M3 `maps/preview/` & M5 `browser/maps/`)

To satisfy `#200` browser outage and offline degradation checks in M3/M5 preview
clients consuming `maps/builders/imagery/manifest.json` and `imagery_policy.json`:

1. Support `?style=satellite` query activation and a `[data-style="satellite"]`
   (or `"Satellite"`) style toggle control.
2. Stream direct tiles from `gibs.earthdata.nasa.gov`, `tiles.maps.eox.at`, and
   `tiles.arcgis.com` with MassGIS layered above EOX/GIBS so offshore HTTP `404`
   responses remain transparent without throwing uncaught page errors.
3. On HTTP `503` / timeout across imagery hosts OR browser offline mode
   (`navigator.onLine === false`), keep the hosted vector basemap `<canvas>`
   rendered (`> 100x100 px`, zero `pageerrors`) and display a visible user status
   badge containing `"Imagery unavailable"` (e.g., `"Imagery unavailable — showing vector basemap"`).

### CLI Usage

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m maps.builders.imagery \
  --mode live \
  --out-dir /tmp/ptown-imagery-out
```




