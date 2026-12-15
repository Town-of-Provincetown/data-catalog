# USGS MacMillan Pier Historical Backfill & Revision Reconciliation (`#148`)

Historical observations for `USGS-420259070105600` (time series `5a8911f1ef0b473dbbb3e5f0ea5618b5`, parameter `00065` gage height, statistic `00011`, native `ft` `NAVD88`, catalog descriptor [`water.history-usgs-macmillan@2026-12-15.1`](../../products/water/records/water.history-usgs-macmillan/2026-12-15.1.json)) are imported directly from the public USGS OGC Continuous API into the shared Town PostgreSQL archive (`obs_series` / `obs_revisions` / `obs_checkpoints`, `kind = "archive"`). Large observation datasets stay outside Git in Town-controlled PostgreSQL.

## Importer Design & Current-Row Isolation

- **Module:** `observations/providers/usgs/history.py` (reusing validation and pagination helpers from `products/water/usgs.py` without `sortby`, following `rel=next` links and sorting chronologically in UTC).
- **Bounded Restartable Windows:** Backfill splits `[2014-12-31T05:00:00Z, end_utc]` into sequential chronological UTC windows (default 180 days, `limit=10000`), acquires `obs_locks`, validates site, series, parameter, statistic, units (`ft` `NAVD88`), UTC range, and quality before committing each window, and persists `obs_checkpoints` after every window.
- **Preservation Guarantees:** Retains exact `0.0` ft and negative NAVD88 readings, preserves upstream `Provisional` vs `Approved` status transitions, keeps full immutable `revision_num` history, and detects missing samples/gaps explicitly without interpolation or coercion to zero.
- **Current-Row Protection:** Backfill writes exclusively to `kind = 'archive'`, never touching `kind = 'current'` rows served by the live 10-minute collector (`/latest`).

## Periodic Older-Revision Reconciliation Strategy

Live 10-minute collection overlaps only 60 minutes, whereas USGS post-event QA/QC edits (`Provisional -> Approved`, gage-height corrections, and upstream withdrawals) often arrive days or months later. Run `reconcile_older_revisions` via `observations/providers/usgs/history.py reconcile` on three rolling tiers:

| Schedule | Lookback | Window Size | Purpose |
| --- | --- | --- | --- |
| Every 6 hours | 30 days | 30 days | Catch near-term provisional QA edits and upstream withdrawals |
| Weekly (Sunday) | 180 days | 90 days | Promote delayed `Provisional -> Approved` transitions |
| Monthly | 365 days | 180 days | Audit full water-year archive consistency and flag `obs_summary_invalidation` spans |

Out-of-order updates carrying an older `provider_revised_at` than the currently accepted revision are ignored (`unchanged`), while newer changes supersede `is_accepted` and enqueue affected dates in `obs_summary_invalidation`. Withdrawals remove missing interior timestamps from default `range()` reads (`is_withdrawn = TRUE`) while retaining immutable prior revisions.

## Live Backfill Verification Evidence (2026-12-15)

| Metric / Check | Observed Result |
| --- | --- |
| **Source span verified** | `2014-12-31T05:00:00Z` through `2026-12-15T06:42:00Z` (`end_utc = 2026-12-15T06:47:34Z`) |
| **Baseline comparison through `2026-12-15T05:06:00Z`** | `423,770` distinct non-withdrawn timestamps (exact match to reference `423,770`) |
| **Full archive through `2026-12-15T06:42:00Z`** | `423,786` accepted rows (`0` withdrawn) |
| **Quality mix (`<= 2026-12-15T05:06:00Z`)** | `412,157` `approved`, `11,613` `provisional` (`412,157` / `11,629` through `06:42:00Z`) |
| **Zero and negative NAVD88 preservation** | `317` exact `0.0` ft readings and `203,742` negative ft readings preserved |
| **Longer intervals (`<= 2026-12-15T05:06:00Z`)** | `132` longer intervals (exact match to reference `132`), including 15m -> 6m transition gap `2026-10-27T14:30:00Z` -> `2026-10-27T19:06:00Z` (`16,560` s) and outage `2026-11-28T18:18:00Z` -> `2026-11-28T19:18:00Z` (`3,600` s, `9` missing intervals) |
| **Storage footprint growth** | Empty migrated DB: `8,281,111` bytes (~7.9 MiB) -> full 423,786-row archive: `329,243,671` bytes (~314.0 MiB DB total; `320,749,568` bytes / ~305.9 MiB `obs_revisions` table + indexes) |
| **Interrupt, checkpoint & idempotent rerun proof** | Stopped after 2 windows (`34,560` rows) and mid-run at `275,309` rows (`2022-11-19T05:00:00Z`); resumed cleanly (`+131,256` rows, `8` boundary overlaps unchanged); re-checking `2026-12-14T00:00:00Z..2026-12-15T05:06:00Z` inserted `0` rows (`292` unchanged) |

### Independent Live USGS OGC Slice Parity Checks

| Slice (`(start, end]`) | Expected Cadence | Matched Rows | Mismatches | Canonical JSONL SHA-256 |
| --- | --- | --- | --- | --- |
| `2018-01-01T23:59:59Z` .. `2018-01-08T00:00:00Z` (Jan 2-7 2018 storm) | 15 min (`900` s) | `577` | `0` | `30c55d6d45c0c3f815ba297bf554c7deb93aec66e73788afed42afa64df76d1b` |
| `2026-11-27T23:59:59Z` .. `2026-11-29T00:00:00Z` (Nov 28 2026 outage gap) | 6 min (`360` s) | `232` | `0` | `1db2880282878347fd0269ef73019a58382a5aefdb3176bae3bb94894634a103` |
| `2026-10-26T23:59:59Z` .. `2026-10-28T00:00:00Z` (15m -> 6m shift) | 15m -> 6m | `109` | `0` | `afe79b6e29dc9b91476d9cc421b01cd26fec32f747fe432576bb200229d24b18` |

## Operator Runbook & Recovery

```bash
# 1. Apply migrations
python -B -m observations.storage.cli migrate --dsn "$DATABASE_URL"

# 2. Run bounded restartable backfill (resumes automatically from obs_checkpoints)
python -B -m observations.providers.usgs.history backfill --dsn "$DATABASE_URL"

# 3. Run periodic older-revision & withdrawal reconciliation
python -B -m observations.providers.usgs.history reconcile --dsn "$DATABASE_URL" --lookback-days 30

# 4. Audit coverage, cadence shifts, and explicit gaps
python -B -m observations.providers.usgs.history audit --dsn "$DATABASE_URL"
```

- **Interrupted Run Recovery:** Re-run `backfill` without `--no-resume`. The importer resumes from `obs_checkpoints.next_start_utc`. If an unexpected hard kill left an unexpired advisory lock row in `obs_locks`, wait for the 900s TTL or clear the stale lock for the dead worker before restarting.
- **Database Restore:** Follow [`docs/operations/observations-db-recovery.md`](../operations/observations-db-recovery.md) using `pg_restore` into an isolated target database and run `audit` to verify row counts match before switching traffic.
