# Forecast history proposal for Tools #49

This is an offline handoff for [#250](https://github.com/Town-of-Provincetown/data-catalog/issues/250).
It has no operational history endpoint. The [index](../../tests/forecast/fixtures/history/v1/index.json)
and its six objects are synthetic. Keep them out of Pages, storage jobs, live displays
and the simulator. The [reader](../../forecast/history.py) deliberately rejects real data.
The [existing inventory](stations.md) remains the evidence for agency access, attribution,
coverage gaps and rolling history.

## Coverage to preserve if approved

| Series | Time and place | Required evidence |
| --- | --- | --- |
| PVHM3 observations | Gauge valid time, ft MLLW 1983–2001 | Preserve gaps between six-minute readings, quality and acquisition timestamp |
| PVHM3 forecast | Gauge issuance and step time, ft MLLW 1983–2001 | Current stageflow supplies a single issuance. Earlier issues need independent capture. |
| CO-OPS 8446121 | Prediction time, ft MLLW 1983–2001 | Retain original query window and calculation provenance. A tide prediction cannot establish observed water level. |
| USGS-420259070105600 | Observation time, ft NAVD88 1988 | Keep series ID, provisional qualifier, revisions and historical cadence changes |
| KPVC | Airport observation time, km/h | Preserve unavailable gusts, units, station ID and quality |
| GFS, HRRR, ECMWF IFS, DWD ICON | Separate wind and pressure with matching model cycle | Retain provider, model, run time, actual issuance, valid times, units and checksummed source subsets |
| GFS-Wave, ECMWF WAM, DWD GWAM | Wave guidance per cycle | Retain units, convention, valid times, quality flags and gaps |

For each of the eleven model datasets resolve the actual coverage of harbor, Cape Cod Bay,
New England, Northeast and North Atlantic separately. Preserve missing grid cells. Pin
the original run manifest and the five subset digests alongside spatial edition hashes.
Coverage is the intersection of available source times and verified extents for the
selected view. A current agency response or an older calculation with a newer correction
cannot reconstruct what staff saw. Record retrieval time separately to support that question.

## Bounded read prototype

The candidate prefix is `data/forecasts/history/v1/`. For a local exercise use the
fixture directory as its root. Hash the raw index bytes and pin that edition for the
session. The production design would require approved, immutable index digests from
a verified release record before any object lookup. Index checksums alone cannot
establish who approved an edition.

- Read at most 256 KiB per index, 512 records and 128 gap intervals. Query a single
  dataset in a half-open window up to 24 hours. A production implementation would
  need discovery by UTC day, dataset and extent, alongside response size limits
  enforced during transport. The scalar limits here are unsuitable for grid packs.
- UTC seconds ending in Z disambiguate the repeated local hour. Filter on `valid_at`.
  Pin `issued_at` for an exact forecast or enumerate all versions explicitly.
  Observations carry null issuance. This pilot excludes pre-issue forecast steps.
- The only pilot pairs are PVHM3 observations in ft MLLW and harbor GFS wind in kt.
  Fixed source IDs and synthetic quality labels distinguish these examples. The wind
  scalar exercises selection only. It has no map geometry. Before real publication,
  add source revision, epoch, run ID, acquisition time, approved quality vocabulary,
  attribution, object type and verified geographic coverage under a separate schema.
- Resolve each path as `objects/<sha256>.json` with 64 lowercase hexadecimal digits.
  Limit each scalar to 16 KiB and verify its raw bytes and metadata against the
  index. Reject the query on an unreadable or mismatched object. A rollback selects
  the earlier approved index, leaving existing objects untouched.
- Explicit gaps distinguish unavailable samples (`missing`) from no longer retained
  intervals (`expired`). Missing coverage or a missing requested issuance returns
  no samples. Treat that as unsupported. Never carry a reading forward or substitute
  another forecast. Expiration of *live* guidance is independent of retention.

Run from the repository root.

```sh
python -B -m unittest tests.forecast.test_history
python -B - <<'PY'
from pathlib import Path
from forecast.history import query
root = Path('tests/forecast/fixtures/history/v1')
index = (root / 'index.json').read_bytes()
def read(name):
    return (root / name).read_bytes()
for dataset, issue in [('water.observed', None), ('forecast.wind.gfs', '2026-10-31T19:00:00Z')]:
    print(query(index, read, dataset, '2026-11-01T04:00:00Z', '2026-11-01T08:00:00Z', issued_at=issue))
PY
```

The fixture contains an expired interval, two distinct local 1 AM readings, two
GFS issuances per valid time and a missing hour. The tests exercise rollover and
rollback using synthetic indexes. Production validation still requires signed-out
reads of approved history and verification through actual rotation and recovery.

## Decisions before capture

The [station inventory](stations.md#access-and-limitations) links approved field
and attribution records for the four agencies. Review durable redistribution and
revisions for each series, and the terms in each model manifest, before copying.
Keep unapproved content and private bucket metadata out of public records.

Storage sizing from the [Dec 23 release](https://github.com/Town-of-Provincetown/data-catalog/actions/runs/51445957116)
measured 30,428,814 bytes across 66 source run directories and 4,920,271 and
4,921,633 bytes for the two spatial editions. At 24 similarly sized complete
editions per day, 30 days of spatial copies alone would be about 3.54 GB decimal.
This illustrative calculation excludes source runs, stations, corrections, indexes,
backups, requests and egress. Price storage-months, operations and delivery with
the selected host before approving a ceiling. Deduplicate identical objects when
estimating actual incremental storage.

The Town must designate an accountable storage owner and decide which sources
and fields to retain, horizon by source, spending limit, permitted consumers,
deletion constraints and recovery objectives. Review an append-only capture
process, tombstones for removed intervals, restoration verification and a
retirement audit before enabling any write or deletion. Keep protected holds
and recovery copies independent of the live publisher. No schedule, access,
retention period, storage location, cost commitment or deletion rule is enabled.
