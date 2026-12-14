# Coordinate, Vertical Datum, Time & Unit Reference Standards

Normative reference specification and machine-readable fixtures for `Town-of-Provincetown/data-catalog` (Issue `#5`).

Machine-readable fixtures in this directory:

- [`crs-and-datums.json`](crs-and-datums.json) — Horizontal CRS definitions, MacMillan local frames, international vs. US survey foot discrepancy, vertical datums, and unverified local offsets.
- [`time-and-units.json`](time-and-units.json) — UTC storage, `America/New_York` DST transitions, timestamp role invariants, meteorological wind-from vs. particle-travel conventions, and physical unit conversion factors.
- [`control-points.json`](control-points.json) — Public Provincetown control points with exact coordinates across `EPSG:2249`, `EPSG:26986`, `EPSG:4326`, MacMillan Town World `(X, Z)`, and MacMillan Pier Local `(xp, zp)`.

---

## 1. Horizontal Coordinate Reference Systems

| Code | Name | Role | `pyproj` `unit_name` | Axis / Coordinate Order |
| --- | --- | --- | --- | --- |
| `EPSG:2249` | NAD83 / Massachusetts Mainland (ftUS) | Canonical local working CRS | `US survey foot` (`1200/3937` m) | `(Easting, Northing)` |
| `EPSG:26986` | NAD83 / Massachusetts Mainland | Canonical metric State Plane CRS | `metre` (`1.0` m) | `(Easting, Northing)` |
| `EPSG:4326` | WGS 84 | Geographic interchange & catalog bounds | `degree` | EPSG axis `(lat, lon)`; GeoJSON `[lon, lat]`; `bbox_wgs84` `[west, south, east, north]` |

Notes:
- Catalog `spatial.horizontal_units` **must** match `pyproj.CRS.from_epsg(n).axis_info[0].unit_name` verbatim (`"US survey foot"` for `EPSG:2249`, `"metre"` for `EPSG:26986`, `"degree"` for `EPSG:4326`).
- Catalog `spatial.bbox_wgs84` is always `[west, south, east, north]`. GeoJSON geometries always use `[longitude, latitude]`.
- Consumer pipelines also encounter `EPSG:26919` (NAD83 UTM Zone 19N, USGS 3DEP 1m DEMs), `EPSG:4269` (NAD83 geographic, NOAA CUDEM), `EPSG:3857` (Web Mercator, MassGIS 2023 ortho tiles & PierKeeper depth/chart XYZ tiles), and `EPSG:6348` (NAD83(2011) UTM Zone 19N, PierKeeper survey ingest). All source CRSs must be transformed explicitly rather than relabeled.

### 1.1 MacMillan Canonical Town World Frame & Pier Local Frame

Defined identically in `macmillan/src/core/coords.ts`, `macmillan/pipeline/build_terrain.py`, and `macmillan/pipeline/build_flood_layers.py`:

- **Origin (`0, 0, 0`) in `EPSG:2249`**:
  - `E0 = 1013485.78` ftUS
  - `N0 = 2846356.57` ftUS
  - `Y = 0.0` ft NAVD88
- **Town World Axes**:
  - `+X = East = E - E0` (US survey feet)
  - `+Y = Elevation up` (ft NAVD88)
  - `-Z = North` (`Z = -(N - N0)`, so `+Z = South`, US survey feet)
  - Inverse: `E = E0 + X`, `N = N0 - Z`
- **MacMillan Pier Local Frame**:
  - `S0 = 291.05` ft (stationing at `(E0, N0)`)
  - `AZ_DEG = 129.2025` deg (`AZ_RAD = radians(129.2025)`)
  - Town `(X, Z)` to Pier `(xp, zp)`:
    - `xp = -X * cos(AZ_RAD) - Z * sin(AZ_RAD)`
    - `zp = S0 + X * sin(AZ_RAD) - Z * cos(AZ_RAD)`
  - Pier `(xp, zp)` to Town `(X, Z)`:
    - `dz = zp - S0`
    - `X = -xp * cos(AZ_RAD) + dz * sin(AZ_RAD)`
    - `Z = -xp * sin(AZ_RAD) - dz * cos(AZ_RAD)`

Note on closed-form NAD83 LCC in `macmillan/src/core/coords.ts`: `coords.ts` implements exact NAD83 LCC using `LCC_M_TO_FTUS = 3937 / 1200` and treats NAD83 and WGS84 as coincident; `pyproj` applies a ~0.56 ft (~0.17 m) NAD83-to-WGS84 transformation across Provincetown. Also note that `EPSG:2249` defines its false easting as `656166.667` ftUS (`200000 m = 656166.666667` ftUS), introducing a constant `0.000333` ftUS (`0.000102` m) easting offset between `pyproj` `EPSG:2249 <-> EPSG:26986` and pure scalar `1200/3937` scaling. Use `pyproj` as the authoritative catalog reference.

### 1.2 US Survey Foot vs. International Foot Discrepancy (`M_TO_FT`)

`macmillan/pipeline/build_terrain.py` and `macmillan/pipeline/build_flood_layers.py` define:

```python
M_TO_FT = 3.280839895  # International foot (1 / 0.3048 m)
```

Whereas `EPSG:2249` uses the **US survey foot**:

```python
M_TO_FTUS = 3937.0 / 1200.0  # 3.2808333333333335 (1200 / 3937 m = 0.30480060960121924 m)
```

The relative difference is **2.0 ppm** (`2.0e-6`):
- In `build_terrain.py`, `M_TO_FT` is applied to **vertical** elevation rasters (`c_m * M_TO_FT`, `u_m * M_TO_FT`), while horizontal warping delegates to `gdalwarp -t_srs EPSG:2249` (which correctly uses US survey feet). For vertical elevations (~100 ft), 2.0 ppm is ~0.0002 ft.
- **Critical hazard**: Applying `M_TO_FT = 3.280839895` horizontally to `EPSG:26986` metric coordinates (`E ≈ 308,911.08 m`, `N ≈ 867,571.22 m`) shifts coordinates by **+2.027 ft East** and **+5.693 ft North** (~**6.043 ft** total horizontal displacement) relative to `EPSG:2249` at MacMillan Pier (`E0, N0`). Never use `3.280839895` (`0.3048` m/ft) for horizontal State Plane conversions.

---

## 2. Vertical Datums & Unverified Local Offset Quarantine

| Datum | Kind | Canonical Epoch | Allowed Units | Positive Direction | Authoritative Source |
| --- | --- | --- | --- | --- | --- |
| `NAVD88` | Orthometric | `NAVD88` | `ft`, `m` | `up` | USGS 3DEP, NOAA CUDEM, MassGIS / FEMA |
| `MLLW` | Tidal | `1983-2001` | `ft`, `m` | `up` | NOAA CO-OPS `8446121` / NWPS `PVHM3` |
| `MLW` | Tidal | `1983-2001` | `ft`, `m` | `up` | Legacy harbor & pier engineering drawings |

Rules:
- `spatial.vertical` cannot be `"unknown"` on geospatial records with valid `native_crs`/`working_crs`. Use `"none"` for 2D planimetric layers or `{datum, epoch, units, positive}` with all four components populated.
- Distinguish elevation (`positive: "up"`) from bathymetric depth (`positive: "down"`, e.g. PierKeeper `depth = lowWaterOffset - elevation`). Mixing sign conventions without explicit negation is an error.
- **Cross-datum `parents` rule (`scripts/catalog/checks.py:geospatial()`)**: When both a child record and a parent record in `record.parents` specify a non-`none` vertical reference, their `(datum, epoch, units, positive)` tuples **must** be identical. Vertical datum or unit conversions must be documented as a separate conversion product or recorded in `transformation` / `dependencies.json` / `registry/relationships/` rather than an unmediated cross-datum `parents` link.

### 2.1 Unverified Local Offset Assumptions (Do Not Apply Town-Wide)

Two hard-coded vertical offsets exist in consumer tools and **must be quarantined as unverified local assumptions**:

1. **`NAVD88_IN_MLW = 4.95` ft** (`macmillan/src/core/coords.ts`, `macmillan/pipeline/build_terrain.py`, `macmillan/pipeline/build_flood_layers.py`):
   - Converts local MacMillan elevations via `elev_MLW_ft = elev_NAVD88_ft + 4.95`.
2. **`5.28` ft (`4.95 + 0.33`) NAVD88-to-MLLW** (`macmillan/src/core/coords.ts`: `MLLW_OFFSET_FROM_MLW = 0.33`; `tools/wind-and-tide/index.html` line 121: `5.28 + 0.02 * grid[...]`).
   - Converts MacMillan `NAVD88` flood reach grids to display `MLLW` via `elev_MLLW_ft = elev_NAVD88_ft + 5.28`.

Neither `4.95` ft nor `5.28` ft is a town-wide NOAA VDatum transformation. Do **not** apply either constant town-wide or across independent surveys without station-specific benchmark verification.

---

## 3. Time, DST, Wind & Physical Units

### 3.1 Time Storage, Display & Meaning Separation

- **Storage**: All catalog timestamps (`retrieved_at`, `update.checked_at`, `observed_at`, `run_at`, `issued_at`, `valid_from`, `valid_to`) must be stored as UTC ISO-8601 strings ending in `Z`. Naive local timestamps are forbidden.
- **Display**: User-facing Harbor tools (`tools/water-level/index.html`, `tools/wind-and-tide/index.html`, `macmillan/src/env/environment.ts`) render in `America/New_York` (`EST` `-05:00` / `EDT` `-04:00`).
  - **Spring forward** (e.g., `2026-03-08`): `06:59Z -> 01:59 EST (-05:00)`, `07:00Z -> 03:00 EDT (-04:00)`. Local wall time `02:30` does not exist.
  - **Fall back** (e.g., `2026-11-01`): `05:30Z -> 01:30 EDT (fold=0, -04:00)` and `06:30Z -> 01:30 EST (fold=1, -05:00)`. A bare local `01:30` without offset or `fold` is ambiguous across two distinct instants 3,600 s apart.
- **Temporal meaning separation (`scripts/catalog/checks.py:times()`)**:
  - Live `service`, `metadata`, and `reference` descriptors must **not** claim `observed_at`.
  - Snapshots (`file`, `download`) require:
    - `observation`: `observed_at` (title must not contain `"live"` or `"current"`)
    - `forecast`: `run_at`, `issued_at`, `valid_from`, `valid_to`
    - `astronomical` / `simulation`: `valid_from`, `valid_to`
  - Ordering invariants: `run_at <= issued_at`, `valid_from <= valid_to`, `issued_at <= retrieved_at`, `observed_at <= retrieved_at`, `retrieved_at <= update.checked_at`.

### 3.2 Wind Direction & Speed Conventions

- **Meteorological wind-from (`deg`)**: Clockwise degrees from True North indicating the direction **from** which wind blows (`0° = N`, `90° = E`, `180° = S`, `270° = W`). Meteorological wind barbs point **upwind** (toward `deg`).
- **Particle / downwind travel direction**: `(deg + 180) % 360`. In screen/Town XZ coordinates (`+X = East`, `+Z = South`), unit downwind motion is `dx = -sin(radians(deg))`, `dz = cos(radians(deg))` (as implemented in `tools/wind-and-tide/index.html`). Confusing wind-from with particle-travel reverses direction by 180 deg.
- **Speed units**: `1 kn (kt) = 1852 / 3600 m/s ≈ 0.514444 m/s`; `1 m/s = 3600 / 1852 kn ≈ 1.943844 kn`.
- **Length units**: International foot `1 ft = 0.3048 m` (PierKeeper depth thresholds `0.3048 m = 1 ft`, `1.524 m = 5 ft`, `7.62 m = 25 ft`); US survey foot `1 ftUS = 1200 / 3937 m ≈ 0.3048006096 m` (`EPSG:2249`).
