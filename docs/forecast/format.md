# V3 Shared Operational Forecast Format

This specification defines the shared JSON contract for operational wind, wave, and mean sea level pressure forecasts delivered to [Harbormaster Forecast](https://github.com/Town-of-Provincetown/tools/issues/3) and the [reference forecast client](../../browser/forecast/index.html).

For live gauges, airport wind and historical coverage, see [Public station readings and playback coverage](stations.md).

## Core principles

1. **Keep observations, forecasts, astronomical predictions, and simulations distinct.** Every manifest and subset records `data_kind` (`observation`, `forecast`, `astronomical`, or `simulation`) and `synthetic` (`false` for operational feeds; `true` only for simulations). The validator rejects operational catalogs that contain `synthetic: true` entries.
2. **Require explicit provenance and expiry.** Every dataset carries `dataset`, `model`, `model_id`, `provider`, `run_time` (UTC `Z`), `issued_at` (UTC `Z`), `retrieved_at` (UTC `Z`), `expires_at` (UTC `Z`), `native_step_seconds`, `valid_times` (sorted UTC `Z`), `units`, `conventions`, `grid`, `coverage`, `provenance`, `license`, `attribution`, `redistribution`, `limitations`, and `missing_value: null`.
3. **Never substitute or hide gaps.** When a region lies outside a model's geographic domain (such as NOAA HRRR over the eastern North Atlantic) or when a wave grid masks land cells, the grid returns `null` (`missing_value`), `coverage.<region>.status` reports `partial` or `unavailable`, and `coverage.<region>.gaps` states the cause.
4. **Prevent mixed or incomplete runs.** `forecast/validator.py` and `forecast/publisher.py` reject runs with missing forecast hours (`completeness.complete !== true`) or mismatched `run_time` values (`completeness.mixed_runs === true`).

## Schemas

- Run manifest: [forecast-manifest.schema.json](../../forecast/schema/forecast-manifest.schema.json)
- Cacheable regional subset: [forecast-subset.schema.json](../../forecast/schema/forecast-subset.schema.json)
- Top-level catalog index: [forecast-catalog.schema.json](../../forecast/schema/forecast-catalog.schema.json)
- Operational freshness status: [forecast-health.schema.json](../../forecast/schema/forecast-health.schema.json)
- Provider monitoring policy: [monitoring-policy.schema.json](../../forecast/schema/monitoring-policy.schema.json)

## Regional views

All operational models publish synchronized subsets across the five Harbormaster Forecast views defined in [regions.py](../../forecast/regions.py):

| Region ID | Label | WGS84 Bounding Box `[W, S, E, N]` | Output Grid Step | Purpose |
| --- | --- | --- | --- | --- |
| `harbor` | Harbor | `[-70.26, 42.01, -70.13, 42.09]` | `0.02 deg` | Provincetown Harbor, Long Point, and MacMillan Pier |
| `cape-cod-bay` | Cape Cod Bay | `[-70.75, 41.68, -69.95, 42.15]` | `0.10 deg` | Cape Cod Bay fetch and approaches |
| `new-england` | New England | `[-71.50, 40.75, -66.50, 44.50]` | `0.50 deg` | Southern New England and Gulf of Maine waters |
| `northeast` | Northeast | `[-77.00, 36.00, -64.00, 45.50]` | `1.00 deg` | US Northeast and Mid-Atlantic shelf storm track |
| `north-atlantic` | North Atlantic | `[-82.00, 20.00, -10.00, 62.00]` | `4.00 deg` | Basin-scale storm and swell generation |

Canonical point stations inside regional subsets (`stations.<key>`) provide exact multi-time extraction at MacMillan Pier (`42.0497, -70.1822`), KPVC Airport (`42.0761, -70.2168`), Cape Cod Bay (`41.90, -70.30`), Offshore Gulf of Maine (`42.25, -69.50`), Inland Cape Cod land check (`41.70, -70.30`), and Eastern North Atlantic (`40.00, -50.00`).

## Time windows, Eastern Time, and 15-minute cursor

- **UTC mapping:** `map_window_to_utc(anchor_utc, window_hours)` maps 12, 24, and 48-hour forecast windows to exact UTC `Z` ticks at 15-minute cursor steps (`49`, `97`, and `193` steps).
- **Eastern Time transitions:** Display formatting converts UTC to `America/New_York` (`EST` `-05:00` or `EDT` `-04:00`), preserving DST transitions (`2026-03-08` spring-forward skipping 02:00-02:59, and `2026-11-01` fall-back distinguishing `fold=0` EDT vs `fold=1` EST).
- **Explicit interpolation labeling:** `interpolate_at_cursor` in [timegrid.py](../../forecast/timegrid.py) and `evaluateCursorSeries` in [forecast-client.mjs](../../browser/forecast/forecast-client.mjs) retain the original `native_timestamps` array. Exact matches report `interpolated: false` (`method: "native_exact"`). Intermediate 15-minute steps report `interpolated: true` and name the two `bracket_times` and `native_step_seconds`. Wind and wave directions interpolate via Cartesian `(u, v)` components to avoid `359 deg / 1 deg` wraparound errors. Missing brackets and times outside the horizon return `available: false` instead of extrapolating.

## Physical units and water datum separation

- **Wind:** `10 m` sustained components (`u10_ms`, `v10_ms`), speed in `kt` (`1 m/s = 1.9438444924406048 kt`), meteorological `wind_from_deg` (clockwise from True North), `wind_toward_deg = (wind_from_deg + 180) % 360`, calm threshold `< 0.05 m/s` (`wind_from_deg: null, calm: true`), and `wind_gust_kt` separate from sustained wind and KPVC station observations.
- **Waves:** Height in `ft` (`1 m = 3.280839895013123 ft`), period in `s` with explicit `period_measure`, directional convention labeled explicitly (`from_deg_true` and derived `toward_deg_true`), separate total sea, wind waves, and swell where provided, and land cells masked as `null`.
- **Pressure:** Mean sea level pressure (`mslp_hpa`, `mslp_inhg = hpa * 0.029529983071445`) separated from surface/station pressure, plus same-run 3-hour change (`delta_3h_hpa`, `delta_3h_inhg`, `trend`). Missing 3-hour history or mismatched `run_time` returns `unavailable`.
- **Tide and surge preservation:** Operational wind, wave, and pressure layers never modify NOAA PVHM3 observed/forecast water levels or NOAA CO-OPS 8446121 harmonic predictions in `MLLW (1983-2001)`. Clients must never add significant wave height or an extra barometric adjustment to PVHM3 surge.

## Sample responses

- Format manifest example: [manifest-example.json](examples/manifest-example.json)
- Format subset example: [subset-example.json](examples/subset-example.json)
