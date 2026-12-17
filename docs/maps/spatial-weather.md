# V5.3 Operational Spatial Weather & Station Observations (`#206`–`#209`)

## Scope & Architecture
V5.3 extends V3 published forecast models (`forecast/spatial/`) into time-indexed spatial grid packs (`weather.wind-10m`, `weather.waves`, `weather.mslp`) hosted on Railway Object Storage (`https://maps-delivery-production.up.railway.app`) while preserving all V3 JSON runs (`browser/data/forecasts/`) and all prior M3/M4 map assets.

The shared zero-build client module (`maps/client/weather.mjs`, mirrored identically at `browser/maps/weather.mjs`) provides:
- **`#207` Wind vectors, particles, and gusts:** Earth-relative `(u10_ms, v10_ms)` vector advection, circular direction interpolation (`0°`/`360°`), explicit calm classification, separate sustained vs gust readouts/legends (null where omitted), HRRR LCC→Earth wind rotation and `-60.92°W` coverage boundary masking, `prefers-reduced-motion` static barbs, and expired-run gating.
- **`#208` Waves & swell separation:** Separate total sea (`wave_height_m`/`ft`, `mean_wave_period`), wind waves, and primary swell; explicit meteorological `from` → travel `toward` convention translation; strict `null` masking for land, missing cells, and `outside_coverage`; explicit `0.16–0.25°` source resolution and Provincetown Harbor breakwater shelter disclaimer; strict prohibition against adding `Hs` to water levels.
- **`#209` Pressure, isobars & stations:** Null-safe marching-squares MSLP isobars (`2`/`4`/`8` hPa intervals), same-run 3h pressure tendency (`delta_3h_hpa` / `delta_3h_inhg`) with zero `-0.0`, unified UTC / `America/New_York` DST-aware cursor (`EST`/`EDT`) and 12/24/48h horizons, synchronized V4 USGS (`NAVD88 1988`), NOAA `PVHM3` (`MLLW 1983-2001`, `-999`/`-9999` masked), and KPVC METAR station overlays cleanly separated from forecasts without inverse-barometer adjustment or silent substitution.

## `#119`–`#123` Source Audit & Endpoint Resilience
- **ECMWF (`ecmwf-ifs`, `ecmwf-wam`):** Direct `https://data.ecmwf.int/forecasts/` returns `HTTP 401`; pipeline uses the official **ECMWF GCP Open Data mirror** (`https://storage.googleapis.com/ecmwf-open-data/`, `200`/`206` with `CORS: *`) as primary with AWS S3 (`https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com/`) fallback.
- **Open-Meteo (`wind.model`, `water.waves`):** Excluded from hosted V5.3 spatial outputs (`redistribution: prohibited`).
- **Station caveats:** `observations.provincetown-ma.gov` is currently NXDOMAIN without CORS; `www.ndbc.noaa.gov` omits CORS (`44018` `404` offline, `44029` `WTMP` only). Browser clients degrade cleanly without extrapolating point readings into regional fields or substituting across datums/models/synthetic data.

## Storage & Bandwidth Report (5 Canonical Views)
Generated via `python -B -m forecast.spatial build` (`forecast/spatial/bandwidth-report.json`):
- **Hosted packs (`weather.wind-10m`, `weather.waves`, `weather.mslp`):** `4,857,809` raw bytes (`1,136,989` gzip bytes) covering all 11 model runs across all 5 views (`harbor`, `cape-cod-bay`, `new-england`, `northeast`, `north-atlantic`).
- **Per-view payload slice sizes (raw / gzip bytes):**
  - `harbor`: `381,076` B / `50,723` B
  - `cape-cod-bay`: `497,429` B / `97,222` B
  - `new-england`: `868,353` B / `215,202` B
  - `northeast`: `1,268,851` B / `314,574` B
  - `north-atlantic`: `1,818,669` B / `447,135` B

## Live Railway Publication (`2026-12-16.6`) & Rollback Drill (`2026-12-16.7` -> `2026-12-16.6`)
- Edition `2026-12-16.6` combines all 14 M3/M4 assets from `2026-12-16.5` with the 3 `#206` spatial weather assets (`17` total assets).
- Negative validation guards verified fail-closed rejection on corrupt SHA-256 checksums, stale/expired runs, synthetic payloads in operational mode, and out-of-coverage cells (`HRRR` east of `-60.92°W`).

### Live Railway Verification Record
- **Live Edition**: `2026-12-16.6` (`manifest_sha256`: `897ba4eea11b2fb5d33cdf7e3a7c371b4f7ce6d4de7ac48913a91fb3e6b46f65`, ETag `"34d53923bd07b37ba3016ccdea1790e2"`, `updated_at`: `2026-12-17T16:59:45Z`)
- **Published M6 Hosted Assets (`17` total assets preserving all `14` M3/M4 assets):**
  - `weather.wind-10m`: `1,499,830` B (`sha256: a9ce9a608537b8ad9a6a5e4ae8b945fea72b12e1c5f5b2e2eee455d960f20de0`) — HTTP `200`, `206` Range (`128` B), `Access-Control-Allow-Origin: https://town-of-provincetown.github.io`
  - `weather.waves`: `1,836,886` B (`sha256: b4f8341520dd89471bcaf36411ccb227b2f2c0917ee7de5c74ae24f136af9cca`) — HTTP `200`, `206` Range, CORS verified
  - `weather.mslp`: `1,521,093` B (`sha256: e3dd9c422ad31655d554230136593d8627afd2720d1d3ff0ed1b01375f482bce`) — HTTP `200`, `206` Range, CORS verified
- **Atomic Rollback Drill (`2026-12-16.7` -> `2026-12-16.6`)**: Rolled back pointer ETag `"a2167e31736407e42b2798f877b7a72b"` -> `"e4ef3ce3e2f9e5d2f9536312c4827399"` in `95.04s`; verified `current.json` points to `2026-12-16.6` (`verified: true`).
