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
