# Mean Sea Level Pressure (MSLP) Model Evaluation (`#122`)

This document describes the four V3 mean sea level pressure (MSLP) datasets for Harbormaster Forecast (`Town-of-Provincetown/tools#5`).

## Model Comparison and Run Alignment

Every MSLP dataset reuses the exact approved atmospheric cycle `run_time` published by its matching wind dataset (`forecast.wind.*`):

| Dataset | Native Variable | Distinct Surface Variable | Resolution | Coverage & Limits |
| --- | --- | --- | --- | --- |
| `forecast.pressure.gfs` | `PRMSL:mean sea level` (Pa) | `PRES:surface` | 0.25° global | Global domain across all 5 views; synoptic scale only. |
| `forecast.pressure.hrrr` | `MSLMA:mean sea level` (Pa) | `PRES:surface` | 3 km CONUS | Explicit `outside_coverage` gap in eastern North Atlantic; never filled from GFS. |
| `forecast.pressure.ecmwf-ifs` | `msl` (paramId 151, Pa) | `sp` | 0.25° global | ~6h publication delay; synoptic scale across all 5 views. |
| `forecast.pressure.dwd-icon` | `PMSL` (Pa) | `PS` | ~13 km global R3B7 | Sampled onto WGS84 subsets; zero `msl` surface mixing. |

## Units and Conversions

- Upstream GRIB2 values arrive in Pascals (`Pa`).
- Catalog subsets store `mslp_hpa` in `hPa` (`Pa * 0.01`, equal to millibars) and `mslp_inhg` in `inHg`.
- Conversion uses the exact constant from `standards/reference/time-and-units.json`:
  - `1 inHg = 33.86388640341 hPa`
  - `mslp_inhg = mslp_hpa * 0.029529983071445`

## Same-Run Three-Hour Changes

- Three-hour pressure change (`delta_3h_hpa`, `delta_3h_inhg`) subtracts `(t - 3h)` from `t` within the **same `run_time` only**.
- Step `+0h` returns `delta_3h_hpa: null`, `delta_3h_inhg: null`, `trend: "unavailable"`, and `change_reason: "missing_history"`.
- Cross-run subtractions fail closed with `change_reason: "incompatible_run"`.
- Trend classes use a `±0.5 hPa/3h` steady band: `rising` (`> +0.5`), `falling` (`< -0.5`), `steady` (`[-0.5, +0.5]`), or `unavailable`.

## Tide and Surge Preservation

- Original NOAA PVHM3 water level observations/forecasts and NOAA CO-OPS 8446121 astronomical tide predictions remain unchanged in `MLLW` (`1983-2001`).
- Never apply inverse barometer adjustments from MSLP onto NOAA PVHM3 storm surge. PVHM3 guidance already incorporates atmospheric forcing.
