# Wind & Tide Survey (`wind`, `#7`)

Inspected consumer: `Town-of-Provincetown/tools` at `origin/prod` (`bc2b4399f5ee4a7139dc5f29bbe0094745b412d3`), file `wind-and-tide/index.html`.

## Embedded Payload Audit & Unpack Recipe

`wind-and-tide/index.html` embeds a gzip-compressed, base64-encoded JSON blob (`1,069,592` base64 chars on line 106) unpacked at runtime via `DecompressionStream('gzip')`.

Verified contents decoded in `/private/tmp/`:
- `homes`: `3,282` building footprint entries `[id, addr, cx, cz, ring]` (`3,218` with parcel-matched addresses, shared parcel addresses possible; default selection `361 Commercial St`, first matching footprint `308981_867807`). Derived from MacMillan `property.buildings` (December 6, 2026 snapshot).
- `roads`: `785` street polylines `[name, width_ft, pts]`. Derived from MacMillan `infrastructure.roads`.
- `core`: `512 x 384` little-endian `Int16` array (`393,216` bytes = `196,608` cells), `31.25 ft` resolution covering `x in [-8000, +8000)`, `z in [-6000, +6000)` ft relative to Canonical Town World Frame `(E0 = 1013485.78, N0 = 2846356.57)` in `EPSG:2249` (`+X = East`, `-Z = North`), scale `0.02 ft` `NAVD88` (`-102.26` to `+108.66` ft `NAVD88`). Derived from MacMillan `flood.reach` (`reach_baseline_core.bin`).
- `town`: `512 x 384` little-endian `Int16` array (`393,216` bytes = `196,608` cells), `62.5 ft` resolution covering `x in [-20000, +12000)`, `z in [-14000, +10000)` ft, scale `0.02 ft` `NAVD88` (`-204.24` to `+117.16` ft `NAVD88`). Derived from MacMillan `flood.reach` (`reach_baseline_town.bin`).

### Reproducible Unpack / Rebuild Recipe

1. Extract the base64 literal inside `atob('...')` in `wind-and-tide/index.html` (`tools@bc2b439`).
2. Decode base64 bytes and decompress with `gzip.decompress(...)` to obtain JSON `{town, core, homes, roads}`.
3. Decode `data["core"]` and `data["town"]` from base64 and unpack `<196608h` (little-endian `Int16`), multiplying by `0.02` for `NAVD88 ft`.
4. To rebuild from MacMillan source products (`property.buildings`, `infrastructure.roads`, `flood.reach`):
   - Quantize `reach_baseline_core.bin` and `reach_baseline_town.bin` (`512x384` `Int16`, `0.02 ft` NAVD88).
   - Export `[id, addr, cx, cz, ring]` for the `3,282` footprints and `[name, width, pts]` for `785` road segments in Canonical Town World Frame coordinates.
   - Serialize compact JSON, gzip-compress, and base64-encode.
5. Helper verification module: `products/wind/unpack_wind_and_tide.py`.

## Synthetic Models & Vertical Datum Assumption

| Catalog ID | Role / Meaning | Key Formula / Assumption |
| --- | --- | --- |
| `demo.wind-field` | `simulation` (`synthetic: true`) | `wind(t, m, p)` for `ECMWF`, `GFS`, `HRRR`, `ICON`; `deg` is meteorological wind-from clockwise from True North; particle flow moves `(deg + 180) % 360`; gust = `round(speed * 1.32 + 2)` kt |
| `demo.tide-surge` | `simulation` (`synthetic: true`) | `height = 5.2 + 4.8 * cos((t - 10.75) * pi / 6.25)`; `surge = 0.38 + 2.05 * exp(-((t - 10) / 7)^2) + 0.23 * cos(t / 3)` (ft MLLW) |
| `demo.extra-water` | `scenario` (`synthetic: true`) | `reach(x, z) = 5.28 + 0.02 * bilinear(grid)` (assumes unverified `+5.28 ft` NAVD88->MLLW offset vs MacMillan `4.95 ft` MLW vs NOAA PVHM3 `5.462 ft`); `perimeter(b)` samples building edges at `<= 5 ft` spacing; adds `+0..+4 ft` uniform wave scenario |
