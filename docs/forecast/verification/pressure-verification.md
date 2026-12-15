# MSLP and Three-Hour Change Verification Report (`#122`)

Verified at `2026-12-15T01:35:17Z` directly against upstream GRIB2 files via `eccodes`.

## Published Runs Aligned With Wind Cycles (`#120`)

| Dataset | Run ID | Bytes (5 regions) | HRRR Eastern Atlantic |
| --- | --- | ---: | --- |
| `forecast.pressure.gfs` | `20261214T1800Z` | 390875 | covered |
| `forecast.pressure.hrrr` | `20261214T1800Z` | 383690 | `outside_coverage` |
| `forecast.pressure.ecmwf-ifs` | `20261214T1800Z` | 390992 | covered |
| `forecast.pressure.dwd-icon` | `20261214T1800Z` | 391561 | covered |

## Moving Synoptic Pressure System at MacMillan Pier (`42.0497N, 70.1811W`)

| Model | Step | Valid UTC | Published MSLP (hPa / inHg) | Raw GRIB2 MSLP (hPa) | 3-Hour Change | Trend |
| --- | ---: | --- | --- | ---: | --- | --- |
| `forecast.pressure.gfs` | +0h | `2026-12-14T18:00:00Z` | 1023.00 / 30.209 | 1023.00 | unavailable (missing_history) | `unavailable` |
| `forecast.pressure.gfs` | +3h | `2026-12-14T21:00:00Z` | 1020.23 / 30.127 | 1020.23 | -2.77 hPa (-0.082 inHg) | `falling` |
| `forecast.pressure.gfs` | +6h | `2026-12-15T00:00:00Z` | 1018.94 / 30.089 | 1018.94 | -1.29 hPa (-0.038 inHg) | `falling` |
| `forecast.pressure.gfs` | +12h | `2026-12-15T06:00:00Z` | 1007.88 / 29.763 | 1007.88 | -6.66 hPa (-0.197 inHg) | `falling` |
| `forecast.pressure.gfs` | +24h | `2026-12-15T18:00:00Z` | 1001.85 / 29.585 | 1001.85 | -1.71 hPa (-0.050 inHg) | `falling` |
| `forecast.pressure.hrrr` | +0h | `2026-12-14T18:00:00Z` | 1023.23 / 30.216 | 1023.23 | unavailable (missing_history) | `unavailable` |
| `forecast.pressure.hrrr` | +3h | `2026-12-14T21:00:00Z` | 1020.73 / 30.142 | 1020.73 | -2.50 hPa (-0.074 inHg) | `falling` |
| `forecast.pressure.hrrr` | +6h | `2026-12-15T00:00:00Z` | 1019.82 / 30.115 | 1019.82 | -0.91 hPa (-0.027 inHg) | `falling` |
| `forecast.pressure.hrrr` | +12h | `2026-12-15T06:00:00Z` | 1008.92 / 29.793 | 1008.92 | -6.82 hPa (-0.201 inHg) | `falling` |
| `forecast.pressure.hrrr` | +24h | `2026-12-15T18:00:00Z` | 1003.07 / 29.621 | 1003.07 | -0.60 hPa (-0.018 inHg) | `falling` |
| `forecast.pressure.ecmwf-ifs` | +0h | `2026-12-14T18:00:00Z` | 1023.52 / 30.225 | 1023.52 | unavailable (missing_history) | `unavailable` |
| `forecast.pressure.ecmwf-ifs` | +3h | `2026-12-14T21:00:00Z` | 1020.13 / 30.124 | 1020.13 | -3.39 hPa (-0.100 inHg) | `falling` |
| `forecast.pressure.ecmwf-ifs` | +6h | `2026-12-15T00:00:00Z` | 1018.09 / 30.064 | 1018.09 | -2.04 hPa (-0.060 inHg) | `falling` |
| `forecast.pressure.ecmwf-ifs` | +12h | `2026-12-15T06:00:00Z` | 1007.32 / 29.746 | 1007.32 | -5.92 hPa (-0.175 inHg) | `falling` |
| `forecast.pressure.ecmwf-ifs` | +24h | `2026-12-15T18:00:00Z` | 1003.10 / 29.622 | 1003.10 | -0.61 hPa (-0.018 inHg) | `falling` |
| `forecast.pressure.dwd-icon` | +0h | `2026-12-14T18:00:00Z` | 1022.93 / 30.207 | 1022.93 | unavailable (missing_history) | `unavailable` |
| `forecast.pressure.dwd-icon` | +3h | `2026-12-14T21:00:00Z` | 1020.71 / 30.142 | 1020.71 | -2.22 hPa (-0.066 inHg) | `falling` |
| `forecast.pressure.dwd-icon` | +6h | `2026-12-15T00:00:00Z` | 1018.59 / 30.079 | 1018.59 | -2.12 hPa (-0.063 inHg) | `falling` |
| `forecast.pressure.dwd-icon` | +12h | `2026-12-15T06:00:00Z` | 1006.63 / 29.726 | 1006.63 | -6.95 hPa (-0.205 inHg) | `falling` |
| `forecast.pressure.dwd-icon` | +24h | `2026-12-15T18:00:00Z` | 1003.10 / 29.622 | 1003.10 | -0.08 hPa (-0.002 inHg) | `steady` |

## Mean Sea Level vs Surface Pressure Proof (`inland_new_england` at `+6h`)

- GFS `PRMSL:mean sea level` = `1016.1` hPa vs `PRES:surface` = `1006.02` hPa (difference `10.08` hPa).
- NOAA PVHM3 tide and storm surge remain completely unchanged in `MLLW` (`1983-2001`).
