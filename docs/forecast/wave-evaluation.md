# V3 Wave and Swell Model Evaluation (`#121`)

This evaluation documents the three operational ocean wave models evaluated for [Harbormaster Forecast](https://github.com/Town-of-Provincetown/tools/issues/4) and [issue #121](https://github.com/Town-of-Provincetown/data-catalog/issues/121).

## Comparison Summary

| Model | Dataset ID | Resolution & Domain | Run Frequency & Horizon | Period Measure | Bearing Convention | Partitions | License & Rights |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **NOAA WAVEWATCH III (GFS-Wave)** | `forecast.waves.gfswave` | `0.16 deg` (~18 km) `atlocn.0p16` (Harbor–Northeast); `0.25 deg` `global.0p25` (North Atlantic) | Every 6h (`00/06/12/18Z`), 48h published (384h upstream) | `PERPW` (primary wave mean period), `WVPER` (wind wave), `SWPER` (primary swell) | Meteorological `from_deg_true` (`DIRPW`, `WVDIR`, `SWDIR`) + derived `toward_deg_true` | Total sea, wind waves, primary swell | U.S. Government Public Domain (`17 U.S.C. 105`), redistribution permitted |
| **ECMWF WAM 0.25° Open Data** | `forecast.waves.ecmwf-wam` | `0.25 deg` (~28 km) global regular lat-lon | Every 6h (`00/06/12/18Z`), 48h published (90–360h upstream) | `mwp` (total sea mean wave period); `pp1d` peak period also upstream | Meteorological `from_deg_true` (`mwd`) + derived `toward_deg_true` | **Total sea only** (wind-wave and swell partitions absent in Open Data and marked `null`) | CC BY 4.0 (`Copyright ECMWF`), redistribution permitted with attribution |
| **DWD GWAM 0.25°** | `forecast.waves.dwd-gwam` | `0.25 deg` (~28 km) global (`85.25°S–89.25°N`) | Every 12h (`00/12Z`), 48h published (174h upstream) | `TM10` (mean period `m10`), `MPWW` (wind wave), `MPTS` (swell) | Meteorological `from_deg_true` (`MWD`, `MDWW`, `MDTS`) + derived `toward_deg_true` | Total sea, wind waves, swell | CC BY 4.0 / GeoNutzV (`DWD Open Data`), redistribution permitted with attribution |

## Physical Limits, Land Masking, and Water-Level Separation

1. **Breakwater shelter and property exposure:** Regional grids (`0.16°–0.25°`, roughly 18–28 km cell spacing) cannot resolve Provincetown Harbor's stone breakwater, Long Point wave refraction, or exposure at individual waterfront parcels. Harbor-scale wave attenuation requires future local SWAN modeling.
2. **Land and coastal masking:** Land cells and unresolved shallow cells are strictly masked as `null` (`missing_value`), never coerced to `0`. Nearest-cell sampling prevents open-ocean values from bleeding across Cape Cod land cells.
3. **Never add wave height to tide or storm surge:** Significant wave height (`wave_height_ft`) represents wave orbital amplitude statistics relative to the instantaneous sea surface, not a uniform still-water increment. Clients must keep `water.observed`, `water.forecast`, and `water.astronomical` (`MLLW 1983-2001`) strictly separate.
