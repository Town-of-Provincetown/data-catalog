# Historical evidence for Forecast #250

Agency backfill can establish observations, later revisions and computed tide
predictions. It cannot establish which files were visible to staff at the time.
Reserve as-published playback for independently verified release artifacts with
their own immutable indexes. An issuance time identifies the forecast version,
while acquisition time identifies when the archive obtained it.

## Local verification

From a clean Catalog checkout with the station capture module installed, supply
a staging directory outside Git. Neither invocation modifies storage services.

```sh
python -B -m forecast.history_backfill --day 2026-12-21 --days 2 /tmp/forecast-review
python -B -m forecast.history_backfill --models /tmp/forecast-review
python -B -m unittest discover -s tests/forecast -p 'test_history*.py'
```

The date selects one completed UTC day by default. Use `--days 2` to cover
two adjacent completed UTC days in one request per source. Each interval
excludes the following midnight. The two-day bound keeps six-minute gauge
series within the 500-record request. Further imports require a separate
request after the provider polling interval.
The station command produces two content-addressed files. Verify the original
bytes against their SHA-256 filenames. The report identifies the station file
and counts non-null values per series. It lists daily first and last
valid samples, rejected values and longest spacing between valid samples.
These spacings describe the returned samples only. They exclude leading
and trailing gaps and do not establish expected cadence. Both files carry
`source: agency-backfill` and `publication_verified: false`. The station file
wraps the approved series under `series` to prevent accidental substitution
for a published station capture. Preserve source timestamps,
station identifiers, quality, datum, attribution and corrections as separate
revisions. The status describes freshness when captured. Use only explicit
sample times for history. Missing or rejected values remain gaps. A missing
series may reflect a timeout, rate limit, incomplete page or unsupported day.
Do not publish these files as verified releases.

Use the [signed-out evidence and approved fields](stations.md) and the
[USGS reconciliation procedure](../observations/usgs-backfill.md) for
longer imports. This bounded probe rejects a USGS next page. The full importer
tracks provisional values, supersession and withdrawals. Historical tide
predictions are recalculated from the requested date. They do not establish
observed levels. NWPS supplies one current forecast issuance and rolling
observations. Pre-issue steps are excluded. Airport wind samples require
verified speed and preserve unreported gusts as missing. Do not repeatedly
query rolling windows for earlier unavailable forecasts. Respect station
polling intervals and rate limits.

The model command validates the rolling index, current and retained predecessor
manifests, exact subset byte counts and hashes across all five extents, and the
current and previous spatial pack checksums. It records identifiers and digests
only. It rejects a changed index or spatial pointer during the scan. This is
a point-in-time inventory. It does not extend the rolling retention window or
certify redistribution of an entire run. Recover earlier releases from retained
and authenticated publication artifacts and apply the model rights checks
before importing anything.

## Signed-out sample

On Dec 24, 2026 at 02:45 UTC, the Dec 21 and 22 UTC days each yielded
240 six-minute samples per series for PVHM3 observations, USGS observations
and tide predictions. The airport had 98 and 105 verified speed readings,
with 20 and 28 unavailable or rejected speeds, respectively. The longest
intervals between verified speeds were 77 and 105 minutes. No original
forecast step for either day was present in the rolling agency response.

On Dec 24, 2026 at 01:49 UTC the Dec 23 UTC day yielded 240 PVHM3 water
observations, two valid steps from the 21:06 UTC forecast issuance, 240
astronomical predictions, 240 USGS samples and 105 verified KPVC wind reports.
The public index exposed six runs per dataset, 66 in total. All 330 subset
hashes and six spatial pack hashes matched. DWD GWAM ran from Dec 21 00Z
through Dec 23 12Z. The other ten datasets ran from Dec 22 12Z through
Dec 23 18Z. These bounds do not imply continuous availability.

## Attribution

Use the [NWS policy](https://www.weather.gov/disclaimer) for NWPS and KPVC,
the [CO-OPS notice](https://www.tidesandcurrents.noaa.gov/disclaimers.html)
for tides and the [USGS licensing guidance](https://www.usgs.gov/data-management/data-licensing)
with the approved station-specific record for USGS. Credit agencies, identify
Town transformations, retain provisional status and exclude unapproved
fields, third-party content and marks. No agency endorsement is implied.

## Reviewed December 14–23 release

The December 24 extension preserves all three daily digests in the
[December 21–23 index](https://forecast-history-reader-production.up.railway.app/v1/objects/23cdfef0a8b9be3272bbffb4746d70c525976f6a41acc3f0afb6eafa1bb1da76).
The Town retrieved December 14–20 observations in batches to limit calls.
One USGS page returned 1,681 records with a limit of 2,000 and no next page.
One CO-OPS query covered December 14 through 21 inclusive. Both series
yielded 1,680 six-minute values after excluding December 21. One rolling
NWPS response provided 1,664 PVHM3 readings. December 17 has gaps between
19:24 and 19:42 UTC and between 19:54 and 21:24 UTC. There were no forecast
steps for these seven days in the current issuance.

KPVC returned the same 134 reports for December 14–17 and December 16–17,
starting December 17 at 02:56 UTC. The separate December 14–15 request
returned no reports. Winds before the first sample remain unavailable.
The Town used the December 14–15, 16–17 and 18–20 responses, spacing calls
at least five minutes apart. Across the seven days, the Town
retained 430 verified speeds and left 55 unverified or missing speeds
unavailable. For each day and each source, use the original retrieval time,
query URL and response with `forecast.history_stations.series` from midnight
UTC to the next midnight (exclusive), setting the horizon to that end time.
Use `forecast.history_backfill.station_report` to write one input per day.
Later agency responses may contain revisions.

## Reviewed December 7–23 release

This extension preserves the ten daily objects in the
[December 14–23 index](https://forecast-history-reader-production.up.railway.app/v1/objects/a57b69162111d4ecb972c4f55e14c63aa14237fb269d2eacc884932635901189).
For December 7 through 13 UTC, the Town reused the December 24 NWPS
response above and queried USGS, CO-OPS and KPVC once each on December 24.
Midnight December 14 was the exclusive cutoff. The USGS response had
1,681 records and no next page at a limit of 2,000. CO-OPS returned
1,920 predictions including December 14. Use the same daily extraction
as above, with the retrieval time of each original response.

Each new day contains 240 PVHM3 readings, 240 USGS readings and 240 tide
predictions. The KPVC response had no airport observations for this period.
The NWPS issuance had no forecast steps for these dates. Those gaps remain.

The [agency index](https://forecast-history-reader-production.up.railway.app/v1/objects/a323d734362fdd5a68b5060b7da03ac3aa8e0973bc83e4c248750766f3c5276e)
identifies seventeen completed UTC days. Verify its SHA-256 against the final path
segment. Fetch each day by replacing that segment with the daily digest.
Verify length and digest before reading. These files never enter the publication
index. A missing day or sample is unavailable. Metadata including freshness,
reference time and expiry describes the original retrieval window. Each daily
file preserves the original input digest, source URLs, attribution and quality.
The Town split the responses at UTC midnight without interpolating observations.
No new use of the rolling model inventory is authorized here.

At revision 42e1e7f run `python -B -m forecast.agency_release /path/to/reviewed/files` on the
sixteen approved station objects to reproduce the index. Only after approval,
supply the archive writer environment and append `--publish`. The existing
create-only writer verifies the recovery copy before writing the primary.
No live release pointers change. A correction requires a new reviewed digest.
For recovery revalidate both copies and revert the consuming client to its
previous revision without removing evidence. See the [policy](../../policy/forecast-history.md).

## March 2025 extension

The [663-day agency index](https://forecast-history-reader-production.up.railway.app/v1/objects/33b15b104330fc55150c8b33ea225f5c2db70b6a971f6f991afc103ba7f9dbbf)
retains all seventeen prior daily digests and adds March 1, 2025 through
December 6, 2026 UTC. The Town collected 22 monthly windows on December
24, 2026. Each starts at 00:00 UTC on the first day and excludes the
next month or December 7, 2026, whichever comes first.

* CO-OPS returned 155,040 predictions at six-minute intervals in ft MLLW.
  Use the existing prediction query with an inclusive last calendar date.
* USGS returned 66,722 MacMillan Pier observations in ft NAVD88, including
  57,081 approved and 9,641 provisional readings. Use the continuous query
  with a limit of 10,000 and discard the inclusive next midnight. No page
  had a next link. March 15–16, 2025 and January 26–28, 2026 have no gauge
  samples. Partial days and changes in cadence remain visible.
* The December 7–13 retrieval above supplied 3,079 additional rolling PVHM3
  observations from November 24, 2026 at 03:42 UTC. The retained NWPS and
  KPVC responses supplied no earlier forecast steps or airport winds.
  No earlier issuance or publication time is inferred from these records.

To reproduce, keep the original response envelopes outside Git as JSON
arrays of query URL, UTC retrieval timestamp and parsed agency response.
Name monthly files usgsYYYYMM.json and coopsYYYYMM.json. Include nwps-7.json
and kpvc-7.json from the prior retrieval. Use the original responses because
later revisions change the input hashes. The output directory must also
contain the sixteen previously approved station objects.

    python -B -m forecast.agency_months /path/to/raw /path/to/reviewed
    python -B -m forecast.agency_release /path/to/reviewed

The first command stages the ordered list of 646 daily input hashes in
months.json. The second verifies the pinned list, source bytes, exact window
and prior days. Confirm the final digest before using the approved writer
with --publish. Up to six independent daily objects are written concurrently.
The index follows all successful readbacks in each bucket, recovery first.
