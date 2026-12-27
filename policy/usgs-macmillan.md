# USGS MacMillan Pier Publication and Reuse Policy (`#142`)

- **Policy ID:** `usgs-macmillan-publication-and-reuse`
- **Policy Revision:** `2026-12-27.1` (adds section 6)
- **Reviewer Role:** Town of Provincetown Harbormaster (`@provincetown-harbormaster`)
- **Decision Date:** `2026-12-15T05:33:27Z` ([Issue #142](https://github.com/Town-of-Provincetown/data-catalog/issues/142))
- **Status:** Approved

## 1. Authorized Source & Attribution

- **Station:** `USGS-420259070105600` (`PROVINCETOWN TIDE GAGE, PROVINCETOWN, MA`)
- **Primary Time Series:** `5a8911f1ef0b473dbbb3e5f0ea5618b5` — Parameter `00065` (Gage height), Statistic `00011` (Instantaneous), native unit `ft`, vertical datum `NAVD88` (`0.0` ft gage zero per [USGS SIR 2020-5048 p.27](https://pubs.usgs.gov/sir/2020/5048/sir20205048.pdf#page=27))
- **Rights & License:** U.S. Government public domain (17 U.S.C. 105) per [USGS Copyrights and Credits](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits)
- **Required Attribution:** `U.S. Geological Survey (USGS) National Water Information System, station USGS-420259070105600, via Town of Provincetown`

## 2. Per-Product Clearance & Allowlists

All four MacMillan Pier USGS catalog products are cleared for **public** access and **permitted** redistribution in native **feet NAVD88**, using reviewed catalog editions that satisfy `schemas/v1/record.schema.json` and live parity checks:

| Catalog ID | Access | Permitted Kinds | Summary of Cleared Public Fields |
| --- | --- | --- | --- |
| `water.station-usgs-macmillan` | `public` | `service`, `file` | Station ID, name, coordinates, series ID, parameter/statistic, `ft`/`NAVD88`, begin UTC, API links, attribution |
| `water.observed-usgs-macmillan` | `public` | `service` | Observed timestamp (`Z`), retrieval time, provider revision time, expiry (`20m` from observation), interval, `gage_height_ft_navd88`, `approval_status`, `qualifier`, `stale`, attribution |
| `water.history-usgs-macmillan` | `public` | `service`, `file`, `download` | Historical UTC observations, revision IDs, `approval_status`, `qualifier`, `withdrawn` status, attribution |
| `water.summary-usgs-macmillan` | `public` | `service`, `file` | `America/New_York` calendar day extrema (`max`/`min` ft NAVD88, UTC timestamps, tie lists), observed range (`ft`), cadence/expected/observed counts, gaps, provisional flag, withhold state, calculation & history editions, attribution |

## 3. Retention, Revisions, Provisional Data, and Gaps

1. **Retention:** Retain observed values, provider revision history, and derived daily summaries **indefinitely** in Town-controlled PostgreSQL with automated daily backups and periodic restoration checks.
2. **Provisional vs. Approved:** Retain and display USGS `approval_status` (`Provisional` or `Approved`) on every observation and flag summaries containing `Provisional` samples, linking the [USGS Provisional Data Statement](https://waterdata.usgs.gov/provisional-data-statement/).
3. **Corrections:** Preserve immutable revisions keyed by `(station, series, observed_at, interval_s)` and `provider_revised_at`. Default queries return the latest accepted non-withdrawn revision; corrections invalidate and rebuild affected `America/New_York` daily summaries.
4. **Withdrawals:** Record upstream deletions/withdrawals explicitly as withdrawn revisions so they are excluded from accepted reads and summaries without fabricating replacements.
5. **Missing Intervals:** Preserve telemetry gaps explicitly. Never interpolate missing samples, coerce missing values to `0`, or substitute NOAA PVHM3 or harmonic tide predictions.

## 4. Explicit Exclusions

- **Datum Conversion Excluded:** Conversion from native feet `NAVD88` to NOAA `MLLW` (`1983-2001` NTDE) is excluded from this decision, except for the use in section 6. NOAA `PVHM3` (`water.observed`, `water.forecast`, `water.station-pvhm3`) and CO-OPS `8446121` (`water.astronomical`) remain separate MLLW products.
- **Flood Thresholds Excluded:** NWS/NOAA flood categories (`action`, `minor`, `moderate`, `major` MLLW) must not be applied directly to USGS `NAVD88` readings under this decision.
- **Private Operations Excluded:** Database credentials, private network identifiers, and unredacted operator logs remain excluded from public distribution.

## 5. Circumstances Requiring a New Steward Review

- Gauge relocation or vertical datum / gage-zero change.
- Changes to USGS public redistribution or provisional-data policy.
- Proposals to convert NAVD88 heights to MLLW for a use outside section 6, or to attach flood-threshold classifications.
- Addition of new sensor parameters or reductions in retention duration.
- A change to the NAVD88 value that NWPS lists for gauge `PVHM3`.

## 6. Conversion to MLLW for Scoring Forecasts

The Harbormaster approved this use on December 27, 2026 ([Issue #273](https://github.com/Town-of-Provincetown/data-catalog/issues/273)).

- **Permitted use:** Score NOAA `PVHM3` water level forecasts against the pier gauge, and draw the gauge beside those forecasts.
- **Formula:** ft `MLLW` = ft `NAVD88` + 5.462. NWPS lists this value for [gauge PVHM3](https://api.water.noaa.gov/nwps/v1/gauges/pvhm3).
- **Check:** At 6,834 high tides from 2017 to 2026, the converted gauge and the NOAA `PVHM3` reading had a median difference of 0.00 ft. The middle 90% ran from -0.13 to +0.16 ft.
- **Reason:** The NOAA feed stayed at exactly 12.98 ft through the high tides of November 27, December 24 and December 25, 2026. It cannot score those tides.
- **Label:** Name USGS as the source, state that the Town converted the reading, and keep the provisional status.

The stored observations stay in native feet `NAVD88`. All other exclusions in section 4 still apply.
