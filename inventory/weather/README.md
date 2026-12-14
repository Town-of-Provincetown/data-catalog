# MacMillan Live Conditions (`weather`, #26)

- **Inspected revisions**:
  - `Town-of-Provincetown/macmillan@origin/prod` (`ce8cd11f2c808cd21b86dc03d2a6b828a6fbebf0`): `src/env/environment.ts`, `src/env/observations.ts`, `scripts/verify_observations.mjs`
  - `Town-of-Provincetown/macmillan@origin/main` (`501ac42a85657de0b0e541d6511b099fa470f9f4`): `src/env/environment.ts` (note: `origin/main` removed `observations.ts`, client expiry timers, and Open-Meteo `timeformat=unixtime` UTC requests; `origin/prod` is the hardened baseline)

## Upstream Reads & Owned Products

| Catalog ID | Edition | Role / Kind | Source & Meaning |
| --- | --- | --- | --- |
| `water.observed` | `2026-12-14.1` | `service` (from `#6`) | NOAA NWPS gauge `PVHM3` observed water level (`api.water.noaa.gov/nwps/v1/gauges/PVHM3` & `/stageflow`) |
| `water.forecast` | `2026-12-14.1` | `service` (from `#6`) | NOAA NWPS `PVHM3` forecast reference |
| `water.astronomical` | `2026-12-14.1` | `service` (from `#6`) | NOAA CO-OPS `8446121` astronomical tide predictions |
| `water.station-pvhm3` | `2026-12-14.1` | `file` (from `#6`) | Station coordinates, datums, and NWS flood thresholds |
| `wind.observed` | `2026-12-14.1` | `service` (owned) | NWS KPVC airport METAR latest observation (`api.weather.gov/stations/KPVC/observations/latest`) |
| `wind.model` | `2026-12-14.1` | `service` (owned) | Open-Meteo atmospheric current model (`api.open-meteo.com/v1/forecast`) |
| `water.waves` | `2026-12-14.1` | `service` (owned) | Open-Meteo marine current wave/swell model (`marine-api.open-meteo.com/v1/marine`) |
| `weather.current` | `2026-12-14.1` | `metadata` (owned) | Composite harbor conditions orchestration, solar ephemeris, and `DEFAULT_WIND_BY_WEATHER` fallback rules |

## Field Mapping & Conventions

### 1. Station Observations (`wind.observed` — KPVC METAR)
- **Endpoint**: `https://api.weather.gov/stations/KPVC/observations/latest`
- **Live spot check (2026-12-14T18:55:00Z)**: Returned `stationId: "KPVC"`, `geometry.coordinates: [-70.22, 42.07]`, `timestamp: "2026-12-14T17:56:00+00:00"`, `temperature: {unitCode: "wmoUnit:degC", value: 15}`, `windDirection: {unitCode: "wmoUnit:degree_(angle)", value: 170}`, `windSpeed: {unitCode: "wmoUnit:km_h-1", value: 18.36}`, `barometricPressure: {unitCode: "wmoUnit:Pa", value: 102370}`.
- **Unit conversions**:
  - Wind speed: `wmoUnit:km_h-1` -> `* 0.539957` knots; `wmoUnit:m_s-1` -> `* 1.94384` knots (`18.36 km/h -> 9.91 kt`).
  - Temperature: `degC * 9 / 5 + 32` -> `degF`.
  - Pressure: `Pa / 100` -> `mb` / `hPa`.
- **Direction convention**: Meteorological wind-from azimuth (`deg` clockwise from true North); scene particle transport uses `azDegToTownXZ(windDirDeg + 180)`.
- **Staleness & clock skew**: `observationTime(p?.timestamp, 90)` accepts `[-300000 ms, +5400000 ms]` relative to `now` (5 min future skew allowance, 90 min expiry).

### 2. Model Forecasts / Nowcasts (`wind.model` & `water.waves` — Open-Meteo)
- **Atmospheric endpoint**: `https://api.open-meteo.com/v1/forecast?latitude=42.0497&longitude=-70.1822&current=temperature_2m,apparent_temperature,relative_humidity_2m,is_day,precipitation,rain,showers,snowfall,weather_code,cloud_cover,wind_speed_10m,wind_direction_10m,wind_gusts_10m,visibility&temperature_unit=fahrenheit&wind_speed_unit=kn&timeformat=unixtime`
- **Marine endpoint**: `https://marine-api.open-meteo.com/v1/marine?latitude=42.0497&longitude=-70.1822&current=wave_height,wave_direction,wave_period,swell_wave_height,swell_wave_direction,swell_wave_period&timeformat=unixtime`
- **Live spot check (2026-12-14T18:55:00Z)**: Both returned `current.time` as UTC Unix seconds (`interval: 900`), `utc_offset_seconds: 0`, `wind_speed_10m` / `wind_gusts_10m` in `kn`, `wave_height` / `swell_wave_height` in `m` (converted in `environment.ts` via `* 3.28084` ft).
- **Separation**: UI labels Open-Meteo outputs explicitly as `modeled` with `America/New_York` timestamp and enforces `observationTime(c?.time, 60)` (`max_age_seconds = 3600`).

### 3. Composite & Illustrative Defaults (`weather.current`)
- `DEFAULT_WIND_BY_WEATHER` (`clear: 6`, `partly_cloudy: 9`, `overcast: 12`, `fog: 5`, `rain: 18`, `snow: 14` kt) are illustrative presets when live feeds are off or failed; they are never station observations.
- When `wind.model` fails while `wind.observed` (KPVC) is available and fresh, `environment.ts` falls back to `kpvcWindKt` / `kpvcWindDir` without fabricating a WMO weather code.
- `PVHM3` MLLW stage conversion in `environment.ts` uses `mllwVal + mlwOffset - 4.95` (local assumption `5.28` ft vs NWPS reported `5.462` ft documented in `water.station-pvhm3`).
