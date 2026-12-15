# Wind Forecast Verification Report (`#120`)

Verified at `2026-12-15T00:59:03Z` against live operational GRIB2 runs for cycle `2026-12-14T18:00:00Z`.

## Published Runs & Independent Provider Comparison (`+6h`, `2026-12-15T00:00:00Z` at MacMillan Pier)

| Dataset | Run ID | Bytes (5 regions) | Raw Speed (kt) | Published Speed (kt) | Raw From (°) | Published From (°) | East North Atlantic |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| `forecast.wind.gfs` | `20261214T1800Z` | 387364 | 21.48 | 21.48 | 178.1 | 178.1 | 7.11 kt @ 327.2° |
| `forecast.wind.hrrr` | `20261214T1800Z` | 368092 | 16.52 | 16.52 | 161.0 | 161.0 | outside_coverage (null) |
| `forecast.wind.ecmwf-ifs` | `20261214T1800Z` | 388343 | 20.23 | 20.23 | 160.5 | 160.5 | 6.01 kt @ 322.3° |
| `forecast.wind.dwd-icon` | `20261214T1800Z` | 386578 | 13.17 | 13.17 | 158.7 | 158.7 | 3.68 kt @ 343.4° |

## Notes
- All four operational models (NOAA GFS, NOAA HRRR, ECMWF IFS, DWD ICON) decoded directly from upstream GRIB2 files via `eccodes`.
- NOAA HRRR grid-relative LCC wind components were rotated to true North/East and cross-checked against Open-Meteo HRRR.
- Points outside NOAA HRRR CONUS coverage (`east_north_atlantic`, `-50.0, 40.0`) explicitly return `outside_coverage` and `null` grid values without substituting any other model.
