# Wave and Swell Verification Report (`#121`)

Verified at `2026-12-15T01:25:26Z` directly against upstream GRIB2 files via `eccodes`.

## Published Runs & Independent Provider Comparison (`+6h`)

| Dataset | Run ID | Bytes (5 regions) | Cape Cod Bay (`41.90N, 70.30W`) | Offshore Gulf of Maine (`42.25N, 69.50W`) | Inland New England (`42.50N, 71.50W`) | Partitions |
| --- | --- | ---: | --- | --- | --- | --- |
| `forecast.waves.gfswave` | `20261214T1800Z` | 623413 | 2.3 ft (raw 2.3 ft) | 3.35 ft @ 4.46s, 175.2° (raw 3.35 ft) | `masked_land` (`null`) | total + wind_waves (+ swell where present) |
| `forecast.waves.ecmwf-wam` | `20261214T1800Z` | 584535 | 2.78 ft (raw 2.78 ft) | 4.17 ft @ 4.29s, 162.0° (raw 4.17 ft) | `masked_land` (`null`) | total sea only (wind_waves/swell null) |
| `forecast.waves.dwd-gwam` | `20261214T1200Z` | 660100 | 1.84 ft (raw 1.84 ft) | 2.4 ft @ 4.15s, 164.3° (raw 2.4 ft) | `masked_land` (`null`) | total + wind_waves (+ swell where present) |

## Coastal Limits
- Regional 0.16°–0.25° grids cannot resolve Provincetown Harbor breakwater shelter or individual property exposure.
- Land cells are strictly masked `null` (`inland_new_england` = `masked_land` across all 3 models; `inland_cape_cod` = `masked_land` on 0.16° GFS-Wave).
- Significant wave height is never added to PVHM3 tide or storm surge.
