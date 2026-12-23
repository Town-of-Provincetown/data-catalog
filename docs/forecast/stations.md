# Public station readings and playback coverage

Use the [station module](../../browser/forecast/stations.mjs) alongside
[forecast-client.mjs](../../browser/forecast/forecast-client.mjs). These are
direct agency reads. The public [catalog observation descriptor](https://town-of-provincetown.github.io/data-catalog/data/observations.json)
returned `enabled: false` and an empty station list on Dec 21, 2026.
It carries no latest readings. A missing station never supplies another station's value.

```js
import { fetchStations } from './stations.mjs';

const feeds = await fetchStations();
const gauge = feeds['water.observed'];
const latest = gauge.status === 'fresh' && Date.now() < Date.parse(gauge.expires_at)
  ? gauge.points.at(-1) : null;
```

## Contract for Tools

`fetchStations()` performs four concurrent signed-out CORS requests. A failed
request, malformed JSON or timeout yields `missing` for the affected series.
`stationUrls(nowMs)` gives the public requests. For cached provider responses
call `stationReadings({pvhm3, coops, usgs, kpvc}, originalRequestStartMs, nowMs)`
with UTC milliseconds. Re-evaluate on clock changes and before display. Keep
the original request time for CO-OPS. A cache read cannot renew its expiry.

| Series | Station and source field | Kind, units and vertical reference | Expiry basis |
| --- | --- | --- | --- |
| water.observed | PVHM3 observed.data[].primary | Observation, ft MLLW 1983–2001 | 20 minutes after latest validTime |
| water.forecast | PVHM3 forecast.data[].primary | Forecast, ft MLLW 1983–2001 | 6 hours after issuedTime |
| water.astronomical | 8446121 predictions[].v | Astronomical prediction, ft MLLW 1983–2001 | 24 hours from request |
| water.observed-usgs-macmillan | USGS-420259070105600 features[].properties.value | Observation, ft NAVD88 1988 | 20 minutes after time |
| wind.observed | KPVC properties.windSpeed.value | Observation, km/h, no vertical datum | 90 minutes after timestamp |

Each entry carries `station`, `kind`, `units`, `datum`, water `epoch`,
`status` and sorted `points`. `reference_at` and `expires_at` are UTC ISO
timestamps when available. Only `fresh` results return points. `clock_skew`
means the reference exceeds the current time by more than five minutes.
`stale` includes exhausted prediction windows. Use only the returned time
range and never interpolate across a missing report. For current observations
use only the last point. An older point in the series does not inherit the
freshness of the latest one. Format UTC with `formatEasternTime` for display.

Group reports by their UTC instant. Identical observations collapse to one
point. Conflicting values or quality flags leave a gap. If that gap is the
newest observation the feed is missing. A live USGS response with a next
page is incomplete, so the adapter withholds the series. Historical backfill
must follow validated agency pagination separately.

Each point has `valid_at`, `value` and `quality`. Synthetic samples, missing inputs and sentinel
values such as −999 and −9999 map to null. NOAA stage and tide points have
no per-value quality flag here. USGS keeps the approval and qualifier and
accepts only Approved or Provisional values from series
`5a8911f1ef0b473dbbb3e5f0ea5618b5`. KPVC includes `direction` in degrees,
`gust` in km/h and the three quality codes. This adapter accepts only
verified (`V`) wind components. A missing gust is not calm wind.

## Signed-out verification and playback

On Dec 21, 2026 at 20:11 UTC the local module ran in a clean Chrome context
under the Tools origin. All four direct provider requests returned HTTP 200
with credentials omitted. USGS, KPVC and CO-OPS were fresh. The last PVHM3
observation at 19:42 UTC and forecast issuance at 09:05 UTC were stale
under the [forecast](../../forecast/monitoring_policy.json) and
[observation](../../observations/monitoring_policy.json) policies. These are
point-in-time checks, not retention guarantees.

| Signed-out request | What was available |
| --- | --- |
| [PVHM3 stageflow](https://api.water.noaa.gov/nwps/v1/gauges/pvhm3/stageflow) | 7,176 observations from Nov 21 at 20:12 through Dec 21 at 19:42 UTC. Five intervals exceeded six minutes, the longest was 90 minutes. One forecast issuance with 72 points. No earlier issuances in this response. |
| [CO-OPS tide table](https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?product=predictions&station=8446121&datum=MLLW&units=english&time_zone=gmt&format=json&begin_date=20261220&end_date=20261221) | 480 six-minute predictions over Dec 20–21 UTC. This is a calculated tide table. It cannot establish past measured water levels. |
| [USGS Jan 1, 2015](https://api.waterdata.usgs.gov/ogcapi/v1/collections/continuous/items?monitoring_location_id=USGS-420259070105600&parameter_code=00065&statistic_id=00011&limit=500&f=json&datetime=2015-01-01T00:00:00Z/2015-01-01T23:59:59Z) | 96 samples. The same query for Dec 21, 2026 returned 201 through 20:00 UTC. The [backfill report](../observations/usgs-backfill.md) documents coverage from Dec 31, 2014 and gaps including a 15-to-6-minute cadence change. Follow provider next links for bounded windows. Provisional history can change. |
| [KPVC latest](https://api.weather.gov/stations/KPVC/observations/latest) and [Dec 20 history](https://api.weather.gov/stations/KPVC/observations?start=2026-12-20T00:00:00Z&end=2026-12-21T00:00:00Z) | Latest speed and direction verified, gust missing. History returned 121 reports. Treat airport wind as a point observation. No permanent archive verified. |
| [Forecast index](https://town-of-provincetown.github.io/data-catalog/data/forecasts/index.json) | All 11 models listed Dec 14 runs, all expired, with empty previous_runs. The [publisher](../../forecast/publisher.py) defaults to five predecessor slots per dataset. Only offer as-issued playback for verified, retrievable runs. Never reconstruct missing runs from observations. |

### Dec 22 verification after automatic publication resumed

At 15:15 UTC, signed-out Chrome on the Tools origin loaded the draft modules
locally and read all four providers directly. Each returned HTTP 200. Only
USGS MacMillan (nine samples) and CO-OPS (960 predictions) passed the checks.
Both PVHM3 series had expired. The latest KPVC wind speed was null with quality
code `Z`. All three unavailable series returned zero points. The historical
USGS request again returned 96 samples. The KPVC request with start and end
advanced one day returned 118 reports for Dec 21 UTC.

Under [publication 51088480418](https://github.com/Town-of-Provincetown/data-catalog/actions/runs/51088480418),
the public [index](https://town-of-provincetown.github.io/data-catalog/data/forecasts/index.json)
listed five previous runs for each of 11 datasets. All 55 predecessor
manifests matched their dataset and run IDs. All 55 harbor files matched
the manifest byte counts and SHA-256 hashes. The public marker was unchanged
across the check.

| Dataset family | Earliest predecessor UTC | Latest predecessor UTC |
| --- | --- | --- |
| HRRR pressure and wind | Dec 21 06Z | Dec 22 06Z |
| DWD GWAM waves | Dec 19 12Z | Dec 21 12Z |
| All other models and layers | Dec 21 00Z | Dec 22 00Z |

For replay, read `datasets[id].previous_runs` from the index, then resolve
each `manifest_path` relative to the index URL. Resolve `subsets.harbor.path`
relative to that manifest. Verify the identities and checksums above before
display. Recheck the publication marker at the end and repeat discovery if
it changed. Slots rotate independently by dataset. Never infer a common
history window, rely on expired links or offer retired guidance as current.

### Rolling spatial history

The [spatial pointer](https://town-of-provincetown.github.io/data-catalog/data/forecasts/spatial/latest.json)
retains the current edition and its immediate predecessor. Each edition
contains three packs for 11 models and layers combined. A change in one
model can rotate the entire edition. This window differs from the five
predecessor slots per point dataset. For historical review, resolve
`editions/<previous_sha256>/manifest.json` beneath the pointer directory.
Verify that digest and every referenced asset hash. Match as-issued runs to
the selected historical time and display its issue date. Keep expired
editions out of current guidance. If the predecessor is absent or rotates
during the read, report unavailable history until discovery is repeated.

At 17:35 UTC on Dec 22, 2026, signed-out Chrome verified both manifests and
all six pack hashes under [publication 51115775944](https://github.com/Town-of-Provincetown/data-catalog/actions/runs/51115775944).
Current edition `c81b0c21` spanned 06Z–12Z model cycles and predecessor
`0304ff93` spanned 00Z–12Z on Dec 22. In the same session the local station
adapter received HTTP 200 from all four agencies. CO-OPS, USGS and KPVC
were fresh. Both PVHM3 series were stale and returned no points.

### Access and limitations

Historical queries above are separate from the live adapter. Preserve source
timestamps and gaps in review mode. Keep station data separate from simulations.
Use a ten-minute interval for the two gauge requests and five minutes for
KPVC, refresh CO-OPS when its window advances, and back off on rate limits.

The approved catalog records for [NWPS observations](../../products/water/records/water.observed/2026-12-14.1.json),
[NWPS forecasts](../../products/water/records/water.forecast/2026-12-14.1.json),
[CO-OPS](../../products/water/records/water.astronomical/2026-12-14.1.json),
[USGS](../../products/water/records/water.history-usgs-macmillan/2026-12-15.2.json)
and [NWS KPVC](../../products/weather/records/wind.observed/2026-12-14.1.json)
permit redistribution of the listed public fields with provider attribution.
Keep archive credentials and unapproved fields out of client responses.
Forecast model terms remain specific to each run manifest.

Run `node --test tests/forecast/*.mjs` for offline checks. To repeat the live
check, serve the two modules from a browser preview, run the example and
inspect the four provider responses and status values in a signed-out browser.
