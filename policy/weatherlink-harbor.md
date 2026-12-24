# Provincetown Harbor Weather Station Publication Policy (`#131`)

- **Policy ID:** `weatherlink-harbor-station-policy`
- **Policy Revision:** `2026-12-15.1`
- **Reviewer Role:** Town of Provincetown Harbormaster (`@provincetown-harbormaster`)
- **Decision Date:** `2026-12-15T05:36:16Z` ([Issue #131](https://github.com/Town-of-Provincetown/data-catalog/issues/131))
- **Implementation Status:** Steward access and retention rules approved; public service publication remains gated on verifying Davis provider terms, municipal records requirements, and live installation metadata.

## Station Identity

- **Catalog Station Key:** `harbor-weather`
- **Public Name:** Provincetown Harbor Weather Station
- **Location:** MacMillan Pier, subject to confirming the installation
- **Steward:** Town of Provincetown Harbormaster
- **Source Attribution:** Town of Provincetown via Davis WeatherLink

## Approved Measurements

Collect and retain all available outdoor environmental measurements while preserving native sampling intervals, measurement units, quality indicators, and subsequent corrections:

- Wind speed, direction, averages, and peak gusts
- Air temperature, relative humidity, and dew point
- Barometric pressure and pressure trends
- Rainfall rates and accumulation
- Solar radiation and UV index
- Additional outdoor environmental measurements as sensors are added

## Access Classification

| Data Product | Access |
| --- | --- |
| Current conditions (`weather.observed-harbor`) | Public |
| Historical observations (`weather.history-harbor`) | Public |
| Hourly, daily, and monthly summaries (`weather.summary-harbor`) | Public |
| CSV and JSON downloads | Public |
| API access | Public, subject to reasonable rate limits |
| Equipment diagnostics and battery status | Staff only |
| Raw vendor responses | Staff only |
| Account information, device identifiers, and network configuration | Restricted |

## Retention and Backups

- Backfill all available historical observations.
- Retain environmental observations and derived summaries indefinitely.
- Preserve original measurements and subsequent corrections.
- Maintain automated daily backups with 30 days of recovery history.
- Maintain an independent monthly backup under Town control and verify restoration quarterly.
- Retain the ability to access historical observations independently of an active WeatherLink subscription.

## Publication Standards and Remaining Verification

- Identify the source, observation time, units, freshness, and data quality.
- Clearly distinguish measured conditions from forecasts and simulations.
- Preserve gaps and flag stale or potentially erroneous readings.
- Complete verification of Davis provider terms, municipal records requirements, and physical station installation details before promoting `weather.*-harbor` catalog records from `candidate` to `approved`.

## Snapshot decision, 2026-12-24 UTC

The station steward approved publication of one fixed history file, `weather.archive-harbor` edition `2026-12-24.1`. The steward considered the Davis website Terms of Use in this decision. No separate written permission from Davis was obtained.

- The decision covers outdoor and barometer readings from June 7 to December 24, 2026 UTC.
- It excludes indoor readings, console health, device identifiers and network details.
- It does not approve the live feed or later editions. `weather.station-harbor`, `weather.observed-harbor`, `weather.history-harbor` and `weather.summary-harbor` stay candidates.
- Municipal records requirements and the physical sensor siting are still unverified.

## Live service decision, 2026-12-24 UTC

The station steward approved public release of the live readings and the continuous history. The steward knew that the Davis website Terms of Use restrict republishing. No separate written permission from Davis was obtained.

- The decision covers edition `2026-12-24.1` of `weather.station-harbor`, `weather.observed-harbor` and `weather.history-harbor`.
- It excludes indoor readings, console health, device identifiers and network details.
- `weather.summary-harbor` stays a candidate.
- To stop publication, remove `OBS_WEATHERLINK_SERVICE_STATUS` from the read service. Copies that others made cannot be recalled.
