# Davis WeatherLink Catalog Integration & Candidate Supplement Evidence (`#135`)

Integration evidence for [`releases/supplements/v4-weatherlink-harbor/2026-12-15.1.json`](../../../releases/supplements/v4-weatherlink-harbor/2026-12-15.1.json) wiring `#131`–`#134` with the shared Railway runtime (`#139`, `#143`, `#144`, `#145`, `#147`) and `#146` catalog browser while keeping WeatherLink independent of USGS (`#152`).

## 1. Steward Decision & External Gate Tracking

Per `@provincetown-harbormaster` decision in `#131` (`2026-12-15T05:36:30Z`, `policy/weatherlink-harbor.json`):

- **Public Identity & Tiering:** Public name `Provincetown Harbor Weather Station`, steward `Town of Provincetown Harbormaster`, attribution `Town of Provincetown via Davis WeatherLink`, indefinite retention for approved public measurements; `staff-only` telemetry diagnostics (`battery_status`, `rx_state`, raw JSON) and `restricted` account/device IDs (`did`, `lsid`, `tx_id`, `station_id`, API secrets) are stripped and denied even on direct URL requests (`403 access_restricted`).
- **Blocked Release Gate (No Live Davis Credentials):** Live Davis WeatherLink v2 API credentials (`WEATHERLINK_API_KEY`, `WEATHERLINK_API_SECRET`, `WEATHERLINK_STATION_ID`) and provider terms verification are not provisioned in this environment. Consequently:
  1. All four catalog records (`weather.station-harbor`, `weather.observed-harbor`, `weather.history-harbor`, `weather.summary-harbor` at edition `2026-12-15.1`) remain **`status: "candidate"`** with **`distribution.kind: "metadata"`**.
  2. Supplement manifest [`releases/supplements/v4-weatherlink-harbor/2026-12-15.1.json`](../../../releases/supplements/v4-weatherlink-harbor/2026-12-15.1.json) remains **`status: "draft"`** (`publisher_revision: 2`), verifiable with `--allow-draft-supplement`.
  3. All integration and storm-replay checks use labeled **synthetic fixture stations** (`harbor-weather-north`, `synthetic: true`). **Synthetic fixture tests do NOT claim live Davis API parity.** Live Davis v2 activation awaits credential provisioning and release-owner sign-off.
- **Direct Local Pilot (`#136`):** Evaluated and closed as **`No-Go (pilot-not-run)`** (`environment/local/PILOT_REPORT.md`); `OBS_ENABLE_WEATHERLINK_LOCAL=false` keeps local collection disabled without affecting cloud scheduling or `#135`.

## 2. Live Public Reference Checks (KPVC, NOAA PVHM3, NOAA CO-OPS 8446121)

Verified live credential-free public feeds used for storm-replay datum & meteorological alignment on `2026-12-15`:

| Reference Feed | Observed Sample / Datum | Live Verification Result |
| --- | --- | --- |
| **NWS `KPVC` (Provincetown Municipal Airport)** | `2026-12-15T05:10:00Z` | HTTP `200`, `15.0 degC` (`59.0 degF`) |
| **NOAA NWPS `PVHM3`** | `2026-12-15T06:24:00Z` | HTTP `200`, `7.86 ft MLLW` (`no_flooding`) |
| **NOAA CO-OPS `8446121` Astronomical** | `2026-12-14T07:06Z .. 2026-12-15T07:06Z` | HTTP `200`, `241` predictions (`8.159` -> `7.623 ft MLLW`) |

## 3. Architecture, Browser Supplement Check, Costs & Rollback

- **Railway Cron Schedules (`environment/integration/railway_wiring.mjs`):** `weatherlink-current` (`*/5 * * * *`), `weatherlink-archive` (`15 * * * *`), `weatherlink-backfill` (on-demand bounded 24h windows), `summaries-nightly` (`30 5 * * *`), gated by `OBS_ENABLE_WEATHERLINK=false` until live credentials are added.
- **Browser Build & Multi-Station Verification:** `python -B -m scripts.catalog --supplement releases/supplements/v4-weatherlink-harbor/2026-12-15.1.json --allow-draft-supplement` resolves all 84 records while keeping frozen V1 (`79` logical datasets / `80` editions / `137` bindings) intact; browser search distinguishes `observed`, `derived`, `predicted`, `forecast`, and `simulated`.
- **Owners & Estimated Incremental Cost:** Harbormaster steward (`@provincetown-harbormaster`) & Catalog Maintainer (`@petergene`); incremental Railway/PostgreSQL cost once activated ≈ `~$2–$5/month` (~45 MiB/yr at 5-minute archive cadence) on top of the shared PostgreSQL + API deployment.
- **Manual Retry & Rollback:** Re-run `node environment/archive/cli.mjs --backfill` or `--reconcile` from `obs_checkpoints`; to roll back, set `OBS_ENABLE_WEATHERLINK=false` and omit `v4-weatherlink-harbor` from `--supplement` builds (returning cleanly to USGS-only or V1 with zero lost data or modified consumer pins).
