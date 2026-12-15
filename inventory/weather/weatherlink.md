# Provincetown Harbor WeatherLink Station Survey (`#131`)

This inventory reconciles the Town steward's policy decision ([`policy/weatherlink-harbor.md`](../../policy/weatherlink-harbor.md)) with Davis WeatherLink v2 API documentation and defines the shared WeatherLink field contract under [`environment/contract/`](../../environment/contract/fields.json).

## Steward Decision (`#131`, `2026-12-15T05:36:16Z`)

- **Public Station Name:** Provincetown Harbor Weather Station
- **Location:** MacMillan Pier, subject to confirming the installation
- **Steward:** Town of Provincetown Harbormaster (`@provincetown-harbormaster`)
- **Attribution:** `Town of Provincetown via Davis WeatherLink`
- **Cleared Public Products:** Current conditions (`weather.observed-harbor`), historical archive (`weather.history-harbor`), hourly/daily/monthly summaries (`weather.summary-harbor`), CSV/JSON exports, and rate-limited API reads.
- **Withheld Access Tiers:**
  - `staff-only`: equipment diagnostics, battery status, raw vendor responses.
  - `restricted`: account information, device identifiers, network configuration.
- **Retention & Backups:** Indefinite retention of observations, corrections, and summaries; automated daily backups (30-day recovery), independent monthly Town-controlled backup, quarterly restore verification, and subscription-independent historical access.

## Public API & Field Semantics

Reference endpoints verified against public [Davis WeatherLink v2 API documentation](https://weatherlink.github.io/v2-api/tutorial):

- **Current conditions:** `GET /v2/current/{station-id}` — instantaneous sensor snapshot (`kind: "current"`) with trailing 2-minute and 10-minute wind averages/gusts and 3-hour barometric trend (`bar_trend`).
- **Historic archive:** `GET /v2/historic/{station-id}?start-timestamp=...&end-timestamp=...` — archive intervals (`kind: "archive"`) using interval-end timestamps (`(observed_at - interval_s, observed_at]`) in 24-hour maximum API query windows.
- **Units & Conventions:** Wind converted from `mph` to `kn` (`* 0.8689762419`); wind direction preserved as meteorological wind-from degrees clockwise from true North (`0–360`, `null` when calm/missing); barometric pressure distinguishes sea-level reduced (`bar_sea_level`) from station pressure (`bar_absolute`); rainfall separates interval increments (`rain_in`) from cumulative day/storm counters (`rain_day_cumulative_in`).

## Verified vs. Unknown Installation Details

| Item | Status | Notes |
| --- | --- | --- |
| Steward access, retention, and public label | Verified (`#131`) | Recorded in `policy/weatherlink-harbor.json` (`2026-12-15.1`). |
| Existing NOAA/NWS weather and tide records | Preserved unchanged | `wind.observed` (KPVC METAR), `wind.model`, `water.waves`, `water.observed` (PVHM3), and `water.astronomical` (CO-OPS 8446121) remain independent V1/V3 records. |
| Davis receiver model, sensor suite, and siting height | Unknown (pending authorized sample) | Requires authorized read-only station/sensor metadata check; `#136` tracks receiver compatibility for local LAN collection. |
| Actual live current/archive cadence & dashboard comparison | Unknown (pending credentials) | Target 5-minute polling pending verification against an authorized `/v2/current` and `/v2/historic` sample. |
| Davis WeatherLink API redistribution terms | Pending legal/terms check | `weather.station-harbor` remains `candidate` (`metadata`-only) until terms and live station verification complete. |
