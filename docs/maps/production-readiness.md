# V5 Maps & Coastal Forecasts Production Readiness (`#212`, `#188`)

## 1. Governance & CI/CD Standard Compliance
- **Town CI/CD Standard:** Verified at `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` revision `254d9311dbfbb85ebca122212c7dde254df65996`.
- **`Town-of-Provincetown/data-catalog` (Level 3 · GA Data Catalog exception):** Scoped branches off `origin/production` merged via squash PRs passing all 5 required `Catalog checks` (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`), `preview`, and post-merge `Catalog Pages`.
- **`Town-of-Provincetown/tools` (`harbormaster-forecast`, Level 2 · Beta):** Merged to `development` passing `Check development tools` and `Release protected tools` (`checked-development`), then promoted atomically via `scripts/promote-tool.sh` through `staging` and `production`.

## 2. Sub-Issue Traceability (`#189`–`#212`)
| Issue | Milestone | Summary | Repository / PR / Commit |
| --- | --- | --- | --- |
| `#189` | V5.1 | Railway Object Storage topology, SigV4 client, isolated restore & cost model | `data-catalog` PR `#213` (`aca7d335`) |
| `#190` | V5.1 | HTTP Range (`206`) & CORS delivery service (`maps-delivery`) | `data-catalog` PR `#214` (`cef87222`) |
| `#191` | V5.1 | V1 map manifest schema, validator & privacy checks | `data-catalog` PR `#216` (`9610073c`) |
| `#192` | V5.1 | Automated staging, promotion, monitor & rollback pipeline | `data-catalog` PR `#220` (`1b33e125`) |
| `#193` | V5.1 | Lightweight global vector basemap (`basemap.global`, z0–z5) | `data-catalog` PR `#217` (`05421622`) |
| `#194` | V5.1 | New England Protomaps MVT archive (`basemap.protomaps-new-england`, z0–z14) | `data-catalog` PR `#218` (`222c7b16`) |
| `#195` | V5.1 | NOAA ENC shoals & detailed nautical chart layers | `data-catalog` PR `#219` (`b0101985`) |
| `#196` | V5.1 | Tideline-style nautical chart validation & live rollback (`2026-12-16.3`) | `data-catalog` PR `#227` (`50019049`) |
| `#197` | V5.2 | Provincetown buildings, addresses & parcel link builder | `data-catalog` PR `#221` (`9f11389c`) |
| `#198` | V5.2 | Roads, paths, MacMillan Pier geometry & coastal structures | `data-catalog` PR `#223` (`81fe2b16`) |
| `#199` | V5.2 | Elevation, topobathymetry Terrarium/hillshade & harbor depth | `data-catalog` PR `#222` (`af2ed01a`) |
| `#200` | V5.2 | Direct-access NASA GIBS, EOX s2cloudless & MassGIS 2023 orthoimagery | `data-catalog` PR `#225` (`e8e21ab8`) |
| `#201` | V5.2 | Navigation aids, marine features, eelgrass & historical shorelines | `data-catalog` PR `#224` (`251729f7`) |
| `#202` | V5.2 | Shared MapLibre client CRS transforms (`us_noaa_nehpgn.tif`) & resolver | `data-catalog` PR `#228` (`dddb9ec7`) |
| `#203` | V5.2 | Forecast, Nautical, Satellite & Terrain MapLibre v8 styles | `data-catalog` PR `#229` (`052a1a0f`) |
| `#204` | V5.2 | Layer controls, legends, feature inspector & shareable view URLs | `data-catalog` PR `#230` (`b2b3fe38`) |
| `#205` | V5.2 | Harbormaster Forecast migration onto shared geographic renderer | `tools` PR `#37` (`eea8d03f`) |
| `#206` | V5.3 | Time-indexed spatial weather grids, `#119`–`#123` audit & `weather.mjs` (`2026-12-16.6`) | `data-catalog` PR `#231` (`649faee3`) |
| `#207` | V5.3 | Wind particles, sustained/gust separation, `prefers-reduced-motion` barbs | `tools` PR `#38` (`7f7d8f1c`), PR `#39` (`cd299349`) |
| `#208` | V5.3 | Wave height, period, direction conventions, swell & harbor-shelter notices | `tools` PR `#38` (`7f7d8f1c`), PR `#39` (`cd299349`) |
| `#209` | V5.3 | Null-safe MSLP isobars, 3h tendency, Eastern DST cursor & station overlays | `tools` PR `#38` (`7f7d8f1c`), PR `#39` (`cd299349`) |
| `#210` | V5.4 | Priority-Flood connected-water grids (`100%` parity) & Q3b datums (`2026-12-16.8`) | `data-catalog` PR `#232` (`73441213`) |
| `#211` | V5.4 | Connected-water exposure, `5.462 ft` datum, `local-data.js` removal & Beta release | `tools` PR `#40` (`9c6170b1`), staging PR `#41` (`edcf6774`, run `50113119128`), production PR `#42` (`abafd093`, run `50113455185`) |
| `#212` | V5.4 | End-to-end verification, cost/outage/rollback drills & release closeout | `data-catalog` (this PR) |

## 3. Geographic Accuracy, Vertical Datums & Exposure Limits
- **Horizontal Accuracy (6 Control Points):** Verified all 6 landmarks in `standards/reference/control-points.json` through `maps/client/coords.mjs` embedding NOAA/NGS `us_noaa_nehpgn.tif` (`sha256: e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d`) within `<= 0.001 ftUS` and `<= 1e-7 deg` (`tests/maps/test_client_coords.mjs`, `8/8` passing). Guarded against the `+6.043 ft` international foot error via exact `1200/3937` US survey foot scaling.
- **Vertical Datum Audit (Q3b):** Verified against **NOAA NWPS `PVHM3` / CO-OPS `8446121`** (`1983-2001` NTDE, `NAVD88 1988`) within `[-70.26, 42.02, -70.13, 42.10]`: `NAVD88 - MLLW = 5.462 ft`, `MLW - MLLW = 0.328 ft`, `NAVD88 - MLW = 5.134 ft`. Legacy `5.28 ft` (`+0.182 ft` delta) and `4.95 ft` (`+0.512 ft` delta) are quarantined and never applied silently.
- **Connected-Water & Exposure Parity:** `flood.reach-core` and `flood.reach-town` achieved `196,608 / 196,608` (`100.00%`, `exact_bytes: true`) parity against `macmillan@06fc8133`. Operational mode suppresses `"simulat"` labels, deduplicates parcel `total_val` once per unique non-null `loc_id`, isolates `308222_864240` as `outside_coverage`, and surfaces `"Potential exposure — not observed damage"` and `"DEM vertical uncertainty (0.33 ft RMSE)"`.

## 4. Accessibility, Mobile, Signed-Out Embed & WebGL2 Verification
- **Signed-out & Embeds:** Both `data-catalog/browser/maps/` and `https://town-of-provincetown.github.io/tools/harbormaster-forecast/` load completely signed-out (`zero` tokens/secrets, zero `innerHTML` sinks, zero `config.js` dependencies) with `Access-Control-Allow-Origin: *` on GitHub Pages and `https://town-of-provincetown.github.io` on Railway `maps-delivery`.
- **WebGL2, Mobile & Reduced Motion:** Verified via `tests/maps/test_client_browser.py` (headless Chromium SwiftShader WebGL2, mobile `390x844` & desktop `1280x800`), `tools/scripts/check-tool.cjs`, `prefers-reduced-motion` static wind barb switching, keyboard scrubbing, and 2D fallback canvas offline continuity (`"361 Commercial St"` resolves offline via `maps/buildings-index.json`).

## 5. Performance, Byte Transfers & Railway Cost Estimates
- **Live Latency & Payload Measurements (`2026-12-16.8`):**
  - `current.json`: `361.3 ms` | `2026-12-16.8/manifest.json`: `429.9 ms` (`21` total assets: `18` hosted + `3` direct imagery).
  - Total hosted storage footprint: `406,859,618` B (`388.0 MiB`) across M3 basemaps (`389.0 MB` byte-range PMTiles), M4 local geography (`11.3 MB`), M6 spatial weather (`4.86 MB` raw / `1.14 MB` gzip across 5 views; `harbor` `50.7 KB` gzip to `north-atlantic` `447.1 KB` gzip), and M7 flood/DEM binary grids (`4 x 393,216 B = 1,572,864 B`).
- **Railway Cost Projection:** Live 7-day Railway GraphQL usage (`collect_railway_usage_report`) projects `$0.0897/mo` compute + `$0.0268/mo` egress = `$0.1165/mo` active runtime usage (`$4.85/mo` modeled baseline in `maps-monitor`), comfortably below `$15.00/mo` warn and `$20.00/mo` critical budget thresholds.

## 6. Outage, Stale-Feed, Licensing & Rollback Drills
- **Live Endpoint Resilience & Licensing:** Open-Meteo (`wind.model`, `water.waves`, `redistribution: prohibited`) excluded from hosted outputs; ECMWF IFS/WAM routed via GCP Open Data mirror (`200`/`206`, `CORS: *`) avoiding `data.ecmwf.int` HTTP `401`; HRRR masked east of `-60.92 deg W`; `observations.provincetown-ma.gov` (NXDOMAIN) and NDBC (`44018` `404`, `44029` `WTMP`-only) degrade without synthetic or cross-datum substitution. All nautical views enforce `"Not for navigation"`.
- **Stale Run (`+36h`), Corrupt Checksum & Outage Fallbacks:** Verified fail-closed rejection of `+36h` expired forecast runs (`SpatialValidationError`), tampered SHA-256 artifacts, unsupported vertical datums (`VerticalDatumError`), and clean offline fallback to `harbormaster-forecast/maps/flood/*.bin` + `maps/buildings-index.json`.
- **Live Atomic Rollback Drills:** Executed live Railway rollback `2026-12-16.7 -> 2026-12-16.6` (`95.04 s`, ETag `"a2167e31..."` -> `"e4ef3ce3..."`), and settled active production pointer at `2026-12-16.8` (`manifest_sha256: 92ed1d9ae6872522f49f35a9209b9823110189ae5ac8d398552d09e1c839adab`).

## 7. Operations, CI/CD Recovery Guards & Cross-Repo Independence
- **Three CI/CD Auto-Recovery Guards:**
  1. `maps-monitor` (Railway cron `10,40 * * * *`, RO `map-published`) continuously verifies live pointer, manifest integrity, HTTP `200`/`206`/CORS, and monthly cost bounds (`maps/pipeline/monitor.py`).
  2. `catalog-pages.yml` (`data-catalog`) enforces `production-hold` and automatically restores the verified preview Pages bundle if post-deploy live verification fails.
  3. `tools/scripts/pages-recovery.sh` & `release.yml` automatically verify `/development/`, `/staging/`, and `/production/` via Playwright (`check-tool.cjs`) and roll back Pages cleanly on verification failure.
- **Operating & Recovery Owners:** `@provincetown-harbormaster` (operations & nautical advisory oversight) and Town of Provincetown Data Catalog maintainers (Railway `maps-delivery` / `maps-builder` / `maps-monitor` and GitHub Pages pipelines).
- **MacMillan, Frozen V1 & PierKeeper Independence:** `Town-of-Provincetown/macmillan` remains cleanly untouched at `06fc8133` (`v1.0.0`/`2026-12-14.1`); frozen V1 (`scripts/catalog --frozen-v1` and `releases/v1/test_deep_privacy.py`) passes cleanly; PierKeeper served strictly as an architectural reference with zero PierKeeper runtime URLs or domains anywhere in code, manifests, or documentation.
