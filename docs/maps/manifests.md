# Versioned Map Manifests and Geographic Metadata (v1)

Version 1 map manifests describe immutable public map layers — vector tiles, raster imagery, elevation rasters, GeoJSON overlays, and binary numeric grids — produced for Town of Provincetown web mapping applications while preserving all frozen V1 catalog records untouched.

- **JSON Schema (Draft 2020-12)**: [`maps/schema/v1/manifest.schema.json`](../../maps/schema/v1/manifest.schema.json)
- **Layer list** (names, colors and legends for people): [`layer-list.md`](layer-list.md)
- **Loader & Validator**: [`maps/manifest.py`](../../maps/manifest.py), [`maps/validate.py`](../../maps/validate.py)
- **Validated Examples & Negative Fixtures**: [`maps/examples/v1/`](../../maps/examples/v1/README.md)

## Versioning and Stability

- Every manifest sets `"schema_version": 1`. Both the root manifest and every nested object enforce `"additionalProperties": false`.
- Manifest and asset editions follow immutable `YYYY-MM-DD.N` identifiers (with a valid calendar date). Never overwrite a published edition when bytes or semantics change; publish a new edition and point `"supersedes"` to the previous manifest edition for rollback.
- Binary tile archives and numeric grids are stored in object storage or accessed directly from upstream providers — never committed under `products/` or `inventory/`. Frozen V1 baseline files under `releases/v1/`, `schemas/v1/`, `products/`, and `inventory/` remain unmodified.
- Editorial clarifications and backward-compatible validator checks remain under `v1`. Breaking field or semantic changes require a new schema version with migration guidance while keeping `v1` schemas available for pinned consumers.

## Top-Level Manifest Structure

| Field | Required | Format / Meaning |
| --- | --- | --- |
| `schema_version` | Yes | Constant integer `1`. |
| `manifest_id` | Yes | Stable lowercase identifier matching `^[a-z0-9][a-z0-9._-]{1,63}$` without `..`. |
| `edition` | Yes | Immutable edition `YYYY-MM-DD.N` with a valid calendar date. |
| `published_at` | Yes | Strict UTC RFC 3339 timestamp ending in `Z`. |
| `assets` | Yes | Non-empty array of asset descriptors with unique `id` values. |
| `catalog_revision` | No | Git SHA or release tag (for example `v1.0.0`) documenting the catalog baseline inspected. |
| `status` | No | `"published"` or `"example"` (self-labels illustrative fixtures). |
| `title`, `description`, `notes` | No | Human-readable metadata and caveats. |
| `supersedes` | No | `null` or `{ "manifest_id", "edition", "sha256"? }` linking the prior edition for rollback (cannot match the manifest's own `manifest_id` and `edition`). |

## Asset Metadata Contract

### Core Identity, Delivery, and Integrity

| Field | Required | Rules |
| --- | --- | --- |
| `id` | Yes | Stable logical ID (`^[a-z0-9][a-z0-9._-]{1,80}$`), unique within `assets[]`, no `..`. |
| `edition` | Yes | Immutable `YYYY-MM-DD.N` with a valid calendar date. |
| `kind` | Yes | `"vector"`, `"raster"`, `"numeric_grid"`, or `"geojson"`. |
| `format` | Yes | Must match `kind`: `vector` → `pmtiles \| xyz`; `raster` → `pmtiles \| xyz \| terrarium`; `numeric_grid` → `int16-grid \| uint8-grid \| float32-grid \| json \| terrarium`; `geojson` → `geojson`. |
| `delivery_mode` | Yes | `"hosted"` (served from Town immutable storage) or `"direct"` (client fetches upstream provider directly). |
| `url` | Yes | Public `https://` URL with a valid globally routable DNS hostname (or global unicast IPv4 / `2000::/3` IPv6 excluding IANA non-globally-reachable, multicast, reserved, site-local, and trailing-dot IP literals), valid non-empty port (`1..65535` if set), no credentials, no raw or percent-decoded ASCII/C1 control characters, unpaired UTF-16 surrogates, or backslashes, no `..` traversal (raw, matrix-parameterized, `{s}`/`{r}`/`{ratio}` template-expanded, or iteratively percent-decoded), no `map-candidates`/`map-restricted` storage bucket hostnames or segments, and no local, loopback, NAT64, or internal hostnames. |
| `sha256` | Hosted | 64-character lowercase hex digest; required and non-null when `delivery_mode == "hosted"`. |
| `size_bytes` | Hosted | Non-negative integer; required and non-null when `delivery_mode == "hosted"`. |

#### Delivery Mode URL Rules

- **`hosted`**: URLs must be concrete archive/file endpoints with no `{...}` template braces, and no `candidate`, `candidates`, `map-candidates`, `restricted`, or `map-restricted` path segments (checked raw, matrix-parameter-stripped, and iteratively percent-decoded). `rights.redistribution` cannot be `"prohibited"`, and every catalog parent must have `rights.redistribution == "permitted"`.
- **`direct`**: Required for public upstream providers whose catalog parent sets `rights.redistribution == "prohibited"` (such as MassGIS Spring 2023 orthoimagery, NASA GIBS, and EOxCloudless). When `format` is `"xyz"` or `"terrarium"`, the URL (excluding any `#fragment`) must include `{z}`, `{x}`, and either `{y}` or `{-y}` in any order — supporting both XYZ `{z}/{x}/{y}` and WMTS/ArcGIS `{z}/{y}/{x}` templates — and may only use standard placeholders (`{z}`, `{x}`, `{y}`, `{-y}`, `{r}`, `{ratio}`, `{s}`) across both raw and percent-decoded forms. Unexpanded custom tokens such as `{tx}` or `{ty}` are rejected. Town-specific `map-candidates` and `map-restricted` bucket hostnames and path segments (including `{s}`/`{r}`/`{ratio}` template expansions and matrix-parameterized segments) are forbidden on all URLs (`hosted`, `direct`, `rights.terms_url`, and `source_editions[].url`).

### Spatial Extent, Zoom, CRS, Resolution, and Numeric Grids

- **`bounds`** (required): WGS84 `[west, south, east, north]` envelope (`-180 <= west < east <= 180`, `-90 <= south < north <= 90`, finite real numbers). Always expressed in WGS84 degrees regardless of `crs`.
- **`minzoom`, `maxzoom`**: Required integers (`0 <= minzoom <= maxzoom <= 24`) for `vector`, `raster`, `pmtiles`, `xyz`, and `terrarium` assets. If either zoom bound is provided, both must be present.
- **`crs`** (required) and **`working_crs`** (optional): Validated against `pyproj.CRS.from_epsg()` and required to resolve to a 2D horizontal geographic or projected CRS (for example `EPSG:4326`, `EPSG:3857`, `EPSG:2249`, `EPSG:26986`). Vertical-only (`EPSG:5703`), compound horizontal+vertical (`EPSG:5498`, `EPSG:6349`, `EPSG:7415`, `EPSG:8750`), and 3D (`EPSG:4979`) codes are rejected.
- **`resolution`** (optional): Positive number or structured object (`{ "value", "units" }`, `{ "degrees" }`, and/or `{ "description" }`).
- **`grid`** (required for `kind == "numeric_grid"`):
  - Required fields: `width` (`>= 1`), `height` (`>= 1`), `cell_size` (positive number or 2-element `[dx, dy]`), `origin_x`, `origin_y`, `scale` (`> 0`), `offset`, `dtype` (`int8`, `uint8`, `int16`, `uint16`, `int32`, `uint32`, `float32`, `float64`), `byte_order` (`little`, `big`, `none`).
  - Optional orientation/registration fields: `cell_size_y`, `row_order` (`north_to_south` or `south_to_north`), `pixel_registration` (`cell_center` or `grid_node`), `origin_convention` (`top_left`, `bottom_left`, `center`, `town_frame_xz`), `row_major`, `units`, `axes`.
  - Consistency rules: `int16-grid` requires `dtype: "int16"`, `uint8-grid` requires `dtype: "uint8"`, `float32-grid` requires `dtype: "float32"`; multi-byte binary grid dtypes (`int16-grid`, `float32-grid`) forbid `byte_order: "none"`, while `json` and `terrarium` numeric grids may use `byte_order: "none"`; optional `grid.units` must be a known, trimmed unit string and, for projected CRSes, must match the CRS horizontal axis unit (for example `ftUS` for `EPSG:2249` and `m` for `EPSG:26986`/`EPSG:3857`, rejecting international-foot `ft` mismatches); integer dtypes require numeric `nodata` to be an integer within the dtype's representable range (for example `[-32768, 32767]` for `int16`) and forbid string `nodata` (such as `"NaN"`); `float32` dtypes require numeric `nodata` to be representable as a finite IEEE-754 single-precision float (while still allowing string `"NaN"` or `null`).
- **`units`** (required): Non-placeholder unit string without leading or trailing whitespace (for example `"m"`, `"ft"`, `"ftUS"`, `"kt"`, `"hPa"`, `"unitless"`).
- **`nodata`**: `number | string | null` (string values cannot be blank/whitespace-only and are forbidden on integer grid dtypes). Required on `numeric_grid` assets and elevation/depth rasters (including `terrarium`). Optional on non-height layers (`null` is standard for vector layers).

### Vertical Datum and Height Semantics

`vertical_datum` (`{ "datum", "epoch", "units", "positive", "station"?, "uncertainty"? }`) accepts `datum` in `NAVD88`, `MLLW`, `MLW`, `LMSL`, `MSL`, `units` in `m`, `ft`, `ftUS`, `positive` in `up`, `down`, and a known non-placeholder `epoch`.

A non-null `vertical_datum` is **mandatory** whenever any of the following hold:

1. `contains_elevation_or_depth` is `true`;
2. `format` is `"terrarium"`;
3. `quantity` (normalized case-insensitively with spaces, hyphens, and dots collapsed to `_`) is a height/depth quantity or compound height term (`elevation`, `depth`, `bathymetry`, `topobathymetry`, `topobathy`, `water_level`, `inundation`, `reach`, `flood`, `flood_reach`, `flood_depth`, `wave_height`, `sounding`, `surge`, `height`, `sea_level`, `mean_sea_level`, `relative_sea_level`, `sea_level_rise`, `water_surface_elevation`, `water_depth`, `surface_elevation`, etc.; non-height meteorological/oceanographic quantities such as `mean_sea_level_pressure`, `sea_level_pressure`, and `water_surface_temperature` do not require a vertical datum);
4. `kind` is `"numeric_grid"` and either `quantity` is omitted, `quantity` is a height/depth quantity, `units` is a length unit (including aliases such as `m`/`meters`, `ft`/`feet`, `ftUS`/`ft-us`/`ft.us`/`us_ft`/`us_survey_foot`, or non-canonical length units like `dm`/`cm`/`mm`/`fathoms`), the asset ID contains a height/depth keyword, or a catalog parent defines a structured `spatial.vertical` datum;
5. A catalog parent defines a structured `spatial.vertical` datum and either the asset uses length units or (unless `contains_elevation_or_depth` is explicitly `false`) a height/depth asset identifier.

Additional checks:
- Setting `contains_elevation_or_depth: false` on a `terrarium` asset, height `quantity`, height/elevation `numeric_grid`, or length-unit asset referencing a vertical catalog parent is rejected as a contradiction (visual shaded relief using `units: "unitless"` remains accepted).
- When `asset.units` resolves to a length unit (`m`, `ft`, `ftUS`, `ft-us`, or other length unit aliases), its canonical unit must match `vertical_datum.units`.
- Never bake unverified local tidal offsets (such as legacy `4.95 ft` or `5.28 ft` approximations) silently into stored numeric grid values; declare the actual stored vertical datum (for example `NAVD88`, epoch `1988`, `ft`, `up`).

### Rights, Attribution, Catalog Parents, and Downstream Metadata

- **`rights`** (required): `access` must be `"public"`; `redistribution` in `permitted | prohibited | conditional`; `license` and `attribution` must be non-placeholder strings; optional `display_warning` (for example `"Not for navigation."`), `cache`, `fields` (normalized and scanned to block personal/owner/mailing column names, also enforced on `feature_id_field`), and `terms_url` (validated as a public HTTPS URL).
- **`parents`** (required, non-empty, deduplicated): Each `{ "id", "edition" }` is resolved against the catalog (`products/*/records/<id>/<edition>.json`, or `releases/v1/index.json` in release-only bundles).
- **`source_editions`** (optional): Array documenting upstream provider vintages, editions, cell lists, scale bands, or sub-region `coverage_bounds` (each entry must provide `edition` or `vintage`).
- **Optional downstream hooks**: `title`, `description`, `notes`, `data_kind`, `synthetic`, `source_layers`, `feature_id_field`, `tile_size`, `tile_scheme`, `encoding`, `limitations`, and `temporal` (`run_id`, `run_time`, `issued_at`, `expires_at`, `valid_from`, `valid_to`, `valid_times`, `native_step_seconds`).

## Mandatory Semantic and Policy Rejections

`maps.validate` accumulates all failures deterministically and rejects:

1. **Invalid JSON, filesystem confinement & numeric hazards**: Symlinks (manifest files, schema files, catalog roots, intermediate directories under `products/` or `releases/v1/`, and leaf records), symlink loops, paths escaping `catalog_root`, unreadable directories or files (`PermissionError`), overlong paths, files larger than 5 MiB, invalid UTF-8, unpaired UTF-16 surrogates (`U+D800`–`U+DFFF`), NUL bytes, duplicate JSON object keys, excessive JSON nesting, non-finite or out-of-IEEE-754-range numbers (`NaN`, `Infinity`, `-Infinity`, oversized integers, `float32` `nodata` overflow), and Python `bool` or float values passed in strict integer fields (such as `tile_size`).
2. **Invalid bounds & coordinates**: `west >= east`, `south >= north`, coordinates outside WGS84 limits, unknown, oversized, vertical-only, compound horizontal+vertical, or 3D EPSG codes, mismatched projected-CRS horizontal `grid.units`, or invalid zoom ranges.
3. **Missing vertical datum on height/depth layers**: Any elevation, bathymetry, topobathy, water-level, flood/reach, or Terrarium asset without a complete `vertical_datum` object, or with mismatched vertical length units.
4. **Restricted, candidate, excluded, or reference-only catalog parents**: Any parent whose catalog record is missing, has `rights.access != "public"`, `status != "approved"`, `rights.review != "approved"`, or `distribution.kind == "metadata"`.
5. **Illegal re-hosting or redistribution laundering**: Any `hosted` asset referencing a catalog parent whose `rights.redistribution != "permitted"`, any `direct` asset referencing a `prohibited` parent without declaring `rights.redistribution: "prohibited"` or a `conditional` parent while claiming `"permitted"`, or any asset referencing a parent with unresolved (`unknown`) redistribution rights.
6. **Hosted integrity & storage-zone leaks**: Missing `sha256` or `size_bytes`, template braces, or candidate/restricted path segments in `hosted` URLs, plus Town `map-candidates`/`map-restricted` bucket hostnames or segments in any URL.
7. **Synthetic lineage stripping**: Any asset referencing a catalog parent with `synthetic: true` that fails to set `synthetic: true`, or any `synthetic: true` asset without a non-empty `rights.display_warning`.
8. **Private paths, credentials, and PII**: Any key, string, credential object (including hyphenated, spaced, and dot-separated credential keys), excessive nested percent-encoding, or raw manifest text matching the catalog privacy scanner (matching `scripts/catalog/checks.py` `PRIVATE`), plus normalized personal/owner/mailing field names in `rights.fields` or `feature_id_field`. Privacy-tainted payloads fail closed immediately with redacted diagnostics, and schema and semantic validation errors never echo untrusted instance values.
9. **Temporal inconsistencies**: Non-UTC timestamps, invalid calendar dates, `expires_at <= issued_at`, `valid_from > valid_to`, or non-increasing `valid_times`.

## CLI and Programmatic Usage

### Command Line

```sh
# Validate one or more manifests (auto-detects catalog root)
python -m maps.validate maps/examples/v1/vector-nautical.manifest.json

# Validate with an explicit catalog root and machine-readable JSON output
python -m maps.validate --catalog-root . --json \
  maps/examples/v1/vector-nautical.manifest.json \
  maps/examples/v1/raster-imagery.manifest.json \
  maps/examples/v1/raster-elevation.manifest.json \
  maps/examples/v1/numeric-grid-flood.manifest.json
```

Exit codes: `0` when all manifests are valid, `1` when any manifest fails loading or validation, `2` on CLI argument errors.

### Python API

```python
from pathlib import Path
from maps import assert_valid_manifest, load_manifest_file, validate_manifest, validate_manifest_file

manifest = load_manifest_file("maps/examples/v1/numeric-grid-flood.manifest.json")
errors = validate_manifest(manifest, catalog_root=Path("."))
assert errors == []

# Or validate a file directly (includes raw UTF-8, size, symlink, and privacy checks)
file_errors = validate_manifest_file("maps/examples/v1/raster-imagery.manifest.json")
assert file_errors == []

# Raise ValueError with formatted diagnostics on invalid payloads
assert_valid_manifest(manifest, catalog_root=Path("."))
```

## Validated Examples

See [`maps/examples/v1/README.md`](../../maps/examples/v1/README.md) for the complete index of the four valid v1 examples (`vector-nautical`, `raster-imagery`, `raster-elevation`, `numeric-grid-flood`) and six isolated negative fixtures under `maps/examples/v1/invalid/`.

## Known Limitations and Steward Verification

Consistent with [`scripts/catalog/README.md`](../../scripts/catalog/README.md), deterministic schema and catalog validation checks metadata integrity and policy compliance locally, but **cannot** certify:

- **Live network availability or remote bytes**: `maps.validate` does not make network requests, verify that remote HTTPS endpoints currently return HTTP 200/206, or hash remote binary archives against `sha256` and `size_bytes`. Build and publication automation verifies checksums against built artifacts before atomic promotion.
- **Legal licensing or redistribution authority beyond catalog records**: Parent rights checks rely on the steward-approved catalog records under `products/`. New sources, license changes, and redistribution clearances still require human steward review under [`docs/governance.md`](../governance.md).
- **Physical geospatial or datum accuracy of tile/grid payloads**: Validating `crs`, `bounds`, `grid`, and `vertical_datum` confirms well-formed, consistent metadata, not that raster/vector geometries align with control points or tidal benchmarks. Downstream builders and release tests verify positional accuracy, datum conversions, and visual rendering separately.
- **Illustrative example placeholders**: Hosted RFC 2606 URLs and zero-byte/empty-SHA-256 entries in unbuilt v1 examples (`status: "example"`) intentionally remain placeholders until downstream tile builders and storage services publish immutable archives.
