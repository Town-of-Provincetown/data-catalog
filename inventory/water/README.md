# Water Level Survey (`water`, `#6`)

Inspected consumer: `Town-of-Provincetown/tools` at `origin/prod` (`bc2b4399f5ee4a7139dc5f29bbe0094745b412d3`), file `water-level/index.html`.

## Live Provider Verification

Checked via read-only HTTPS GET on `2026-12-14T18:41:35Z`:
- `https://api.water.noaa.gov/nwps/v1/gauges/PVHM3`: returned `lid = "PVHM3"`, `name = "Atlantic Coast at Provincetown Harbor (IN MLLW)"`, coordinates `(42.0497, -70.1822)`, flood categories (`action = 11.5`, `minor = 13`, `moderate = 14`, `major = 15` ft MLLW), and NWPS vertical datum relationships (`NAVD88` surface offset `5.462` ft relative to MLLW).
- `https://api.water.noaa.gov/nwps/v1/gauges/PVHM3/stageflow`: returned `observed` (`pedts = "HMIRG"`, 7,192 points, `primary` in ft MLLW, `secondary = -999` sentinel) and `forecast` (`pedts = "HMIFE"`, `issuedTime = "2026-12-14T09:06:00Z"`, 72 hourly points).
- `https://api.tidesandcurrents.noaa.gov/api/prod/datagetter` (`station=8446121`, `product=predictions`, `datum=MLLW`, `units=english`, `time_zone=gmt`): returned 6-minute harmonic tide predictions (`240` points for `2026-12-14`).
- `https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations/8446121/datums.json`: confirmed `1983-2001` National Tidal Datum Epoch (`MLLW = 4.02`, `MLW = 4.35`, `MSL = 9.05`, `MHW = 13.64`, `MHHW = 14.10` ft on station datum).

## Field and Time Semantics Mapping

| Tool usage (`water-level/index.html`) | Catalog ID | Source field mapping | Semantic guarantees |
| --- | --- | --- | --- |
| `API` (`nwps/v1/gauges/pvhm3`) | `water.station-pvhm3` | `flood.categories.{action,minor,moderate,major}.stage`, `latitude`, `longitude`, `datums` | 1983-2001 NTDE MLLW ft; station-specific offsets not valid elsewhere |
| `sf.observed.data` (`primary > -900`) | `water.observed` | `validTime` (UTC `Z`) -> `observed_at`, `primary` -> ft MLLW | Never labeled as live/current snapshot; `-900`/`-999` sentinels filtered |
| `sf.forecast.data` (`primary > -900`) | `water.forecast` | `forecast.issuedTime` -> `issued_at`, `validTime` -> `valid_at`, `primary` -> total ft MLLW | Surge computed only when forecast and astronomical prediction exist within 30 min; missing surge != 0 |
| `datagetter?product=predictions` | `water.astronomical` | `t` (`YYYY-MM-DD HH:MM` GMT -> `Z`) -> `valid_at`, `v` -> ft MLLW | 10-day horizon (`now + 10*DAY`); astronomical tide only, no surge |

All UTC timestamps are displayed in `America/New_York` via `Intl.DateTimeFormat`, preserving DST spring-forward (23-hour day) and fall-back (25-hour day) transitions without assuming fixed 24-hour calendar days in chart tick loops.

## Related V4 Gauge Survey

- [USGS MacMillan Pier Tide Gauge (`USGS-420259070105600`, `NAVD88`, `#141`)](usgs.md) — separate feet NAVD88 observation series; NOAA `PVHM3` and `8446121` MLLW products above remain untouched.

