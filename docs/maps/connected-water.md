# V5.4 Connected-Water Reach Grids & Verified Vertical Datums (`#210`)

## Benchmark-Verified Vertical Datum Policy (Q3b)
Verified against **NOAA NWPS `PVHM3` / CO-OPS `8446121`** (`1983-2001` National Tidal Datum Epoch, `NAVD88 1988`) within Provincetown Harbor bounds (`[-70.26, 42.02, -70.13, 42.10]`):
- `NAVD88 - MLLW = 5.462 ft` (`elev_NAVD88 = elev_MLLW - 5.462`)
- `MLW - MLLW = 0.328 ft` (`0.100 m`)
- `NAVD88 - MLW = 5.134 ft` (`5.462 - 0.328`)
- Legacy unverified local offsets (`5.28 ft`, delta `+0.182 ft`; `4.95 ft`, delta `+0.512 ft`) are quarantined in `maps/datums/datums.json` for parity documentation only and never silently applied. Unsupported datums, invalid epochs, non-finite inputs, or out-of-domain coordinates raise `VerticalDatumError` fail-closed.

## Connected-Water Priority-Flood Parity (`maps/builders/flood/`)
Rebuilt `flood.reach` via 4-connected min-heap Priority-Flood (`dem <= -3.0 ft` outer-border sea seeding on `town`, and `sample_town_on_core_grid` border seeding on `core`), decoding `-32768` NODATA to `NaN` prior to `0.02 ft` scaling:
- **`flood.reach-town` (`512x384`, `62.5 ftUS`, `EPSG:2249`, `origin_convention: town_frame_xz`):** `196,608 / 196,608` cells (`100.00%` bit-identical to `macmillan@06fc8133` `reach_baseline_town.bin`, `47,599` disconnected depression cells, `sha256: d3ba4d71a6bb7d6d0a31028a6d7071e48074f92c6c7e01e4da125433a3a3151e`).
- **`flood.reach-core` (`512x384`, `31.25 ftUS`, `EPSG:2249`, `origin_convention: town_frame_xz`):** `196,608 / 196,608` cells (`100.00%` bit-identical to `macmillan@06fc8133` `reach_baseline_core.bin`, `61,526` disconnected depression cells, `sha256: 5f7a0c7221976a7cfa9ca7f60b95b5b75f384f2369ad302375e457c28d02bd1a`).
- **MacMillan Exposure Benchmarks (`NAVD88`):** `8.5 ft -> 23`, `10.5 ft -> 622`, `14.0 ft -> 1,080` structures.

## Shared Zero-Build Client (`maps/client/flood.mjs` & `browser/maps/flood.mjs`)
- Enforces Q3b datum conversions, `-32768 -> NaN` fail-closed bilinear stencil sampling, unique non-null `loc_id` parcel `total_val` deduplication, explicit `outside_coverage` flagging for outlier `308222_864240`, operational output free of simulation labels, and mandatory notices (`"Potential exposure — not observed damage"`, `"DEM vertical uncertainty (0.33 ft RMSE)"`).

## Live Railway Publication (`2026-12-16.8`)
- **Live Manifest:** `2026-12-16.8` (`21` total assets preserving all M3/M4/M6 assets; `manifest_sha256: 92ed1d9ae6872522f49f35a9209b9823110189ae5ac8d398552d09e1c839adab`, ETag `"037a9cf55f0c4cb91630c2bf268d0e0e"`).
- **Verified Hosted Grids (HTTPS `200`, `206` Range, `Access-Control-Allow-Origin: https://town-of-provincetown.github.io`, `393,216` B each):**
  - `flood.dem-core`: `9c9434fc9c65c2909b7c27e562fd836c46458475b12ba23044ff129cf760dcdb`
  - `flood.dem-town`: `1459e581091f82b89017e5dade1da1eaf73b57a96a8c0a6b0c3385c9db0cb94b`
  - `flood.reach-core`: `5f7a0c7221976a7cfa9ca7f60b95b5b75f384f2369ad302375e457c28d02bd1a`
  - `flood.reach-town`: `d3ba4d71a6bb7d6d0a31028a6d7071e48074f92c6c7e01e4da125433a3a3151e`
