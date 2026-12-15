# V3 Wind Forecast Model Evaluation (`#120`)

This evaluation documents the four numerical weather prediction (NWP) atmospheric models tested for [Harbormaster Forecast](https://github.com/Town-of-Provincetown/tools/issues/3) and [issue #120](https://github.com/Town-of-Provincetown/data-catalog/issues/120).

## Comparison Summary

| Model | Dataset ID | Domain & Coverage | Native Resolution | Horizon (Published / Upstream) | Update Cycle | Native Step | License & Redistribution | Key Restrictions |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **NOAA GFS 0.25°** | `forecast.wind.gfs` | Global (`[-180, -90, 180, 90]`); full coverage in all 5 views | `0.25 deg` (~25 km) regular lat-lon | 48h published (384h upstream) | Every 6h (`00/06/12/18Z`) | 3h subset (1h upstream 0..120h) | U.S. Government Public Domain (`17 U.S.C. 105`), redistribution permitted | Coarse ~25 km grid cannot resolve harbor breakwater or town-street wind channeling. |
| **NOAA HRRR 3 km CONUS** | `forecast.wind.hrrr` | CONUS LCC (`[-134.1, 21.14, -60.92, 52.62]`); full Harbor/Cape Cod Bay/New England/Northeast, **partial North Atlantic** | `3 km` Lambert Conformal Conic (`1799 x 1059`) | 48h synoptic (`00/06/12/18Z`), 18h hourly runs | Hourly (48h every 6h) | 3h synoptic subset (1h upstream) | U.S. Government Public Domain (`17 U.S.C. 105`), redistribution permitted | No eastern North Atlantic coverage (east of ~60.9°W); grid-relative `(u, v)` vectors require LCC convergence rotation to true north. |
| **ECMWF IFS 0.25° Open Data** | `forecast.wind.ecmwf-ifs` | Global (`[-180, -90, 180, 90]`); full coverage in all 5 views | `0.25 deg` (`1440 x 721`, longitude starting at `180°`) | 48h published (90–360h upstream) | Every 6h (`00/06/12/18Z`) | 3h (`0..144h`) | CC BY 4.0 (`Copyright ECMWF`), redistribution permitted with attribution | 10 m wind gust (`10fg`, max over past 3h) is absent at `step=0h` (`null`). S3 mirror throttles aggressive unthrottled requests (`data.ecmwf.int` primary + backoff). |
| **DWD ICON Global** | `forecast.wind.dwd-icon` | Global (`[-180, -90, 180, 90]`); full coverage in all 5 views | Icosahedral R3B7 unstructured mesh (`2,949,120` cells, ~13 km) | 48h published (180h 00/12Z, 120h 06/18Z) | Every 6h (`00/06/12/18Z`) | 3h subset (1h upstream 0..78h) | CC BY 4.0 / GeoNutzV (`DWD Open Data`), redistribution permitted with attribution | Unstructured mesh requires `CLAT`/`CLON` coordinate mapping via spherical KD-tree. `VMAX_10M` gusts absent at `PT000H00M` (`null`). |

## Conventions and Separation Rules

- **Units and vector conventions:** All published wind speeds and gusts use international knots (`1 m/s = 1.9438444924406048 kt`). Sustained components `(u10_ms, v10_ms)` are Earth-relative (`+u` East, `+v` North). Bearings use meteorological `wind_from_deg` (clockwise from True North) alongside `wind_toward_deg = (wind_from_deg + 180) % 360`. Calm winds (`< 0.05 m/s`) return `wind_from_deg: null` and `calm: true`.
- **Distinct quantities:** 10 m sustained wind, surface gusts, KPVC METAR station observations (`wind.observed`), and analytical demonstration curves (`demo.wind-field`) remain strictly separated.
- **No silent substitution:** Queries outside HRRR CONUS coverage return `status: "outside_coverage"` and `null` values rather than falling back silently to GFS, ECMWF, or DWD ICON.
