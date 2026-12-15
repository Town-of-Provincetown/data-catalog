# USGS MacMillan Pier 10-Minute Current Collector Runbook (`#150`)

The scheduled current collector (`observations/providers/usgs/current.py`) polls only `USGS-420259070105600` (time series `5a8911f1ef0b473dbbb3e5f0ea5618b5`, parameter `00065` gage height, statistic `00011`, native `ft` `NAVD88`) every 10 minutes on Railway (`*/10 * * * *`), persists validated batches into shared PostgreSQL (`kind = "current"`), emits `#145` health events, and exposes `UsgsCurrentHandler` for `#144` API `/latest` reads with **zero upstream calls per reader request**.

## Collection, Catch-Up & Freshness Invariants

- **Bounded Overlap & Catch-Up:** Each run queries `[anchor - overlap_minutes, now_utc]` (default `overlap_minutes = 60`, capped at `7` days catch-up on missed schedules) without `sortby` and follows `rel=next` pagination with 429 retry/backoff.
- **Validation & Persistence Order:** Every feature must match `USGS-420259070105600`, series `5a8911f1ef0b473dbbb3e5f0ea5618b5`, `00065`/`00011`, `unit_of_measure == "ft"`, `NAVD88`, and non-synthetic origin. Validated rows (`zero` and `negative` values preserved) are persisted transactionally to `obs_revisions` **before** updating `obs_checkpoints` or evaluating `/latest`.
- **Non-Regression & Archive Isolation:** Concurrent `#148` backfill writes only `kind = "archive"`, while `/latest` reads `kind = "current"`; overlapping or replayed collector runs cannot duplicate rows or move `/latest` backward. No NOAA, predicted, or simulated substitutions are ever performed.
- **20-Minute Expiry & Failure Behavior:** Every reading expires at `observed_at + 1200s` (`expires_at`). Even on HTTP 200, observations older than 1200s are marked `status = "stale"` in both `/latest` and `#145` health events. On upstream HTTP error, empty window, or wrong units, the collector records `provider_failure` or `missing_data` in `obs_health_events` while retaining `last_good` (`source_time`) visible.

## Live Collection Verification (`2026-12-15`)

An authorized live run against `USGS-420259070105600` into PostgreSQL `obs_test` matched an independent `fetch_usgs_window` query at `2026-12-15T06:48:00Z` with zero discrepancies:

| Field | Observed Collector / `/latest` API Value | Independent USGS OGC Match |
| --- | --- | --- |
| **Collection window** | `2026-12-15T04:54:15Z .. 2026-12-15T06:54:15Z` | Verified identical |
| **`observed_at` / `expires_at`** | `2026-12-15T06:48:00Z` -> `2026-12-15T07:08:00Z` (`+1200s`) | Exact timestamp match |
| **`retrieved_at`** | `2026-12-15T06:54:15Z` | Recorded on ingest |
| **Measurement (`gage_height_ft_navd88`)** | `2.7` `ft` (`NAVD88`) | Exact value match |
| **`approval_status` / `quality`** | `Provisional` / `provisional` | Exact status match |
| **`ObservationAPI` `/latest` status** | `fresh` (0 upstream calls across repeated reads) | Clean store read |

## Proposed Approved Service Descriptor (`#152` Handoff)

`water.observed-usgs-macmillan` stays `status: "candidate"` (`distribution.kind: "metadata"`) until `#152` release review registers edition `2026-12-15.2` with:
- `status: "approved"`, `role: "service"`, `parents: [{"id": "water.station-usgs-macmillan", "edition": "2026-12-15.2"}]`, `supersedes: {"id": "water.observed-usgs-macmillan", "edition": "2026-12-15.1"}`
- `distribution: {"kind": "service", "url": "https://observations.provincetown-ma.gov/v1/environment/stations/usgs-macmillan/latest", "max_age_seconds": 1200}`
- `rights.access: "public"`, `rights.review: "approved"`, `rights.fields`: permitted public fields from `policy/usgs-macmillan.json`.

## Manual Replay & Rollback

```bash
# Manual catch-up / replay (e.g., 4-hour overlap)
python -B -m observations.providers.usgs.current --dsn "$OBS_DB_WRITE_URL" --overlap-minutes 240

# Offline smoke check
python -B -m observations.providers.usgs.current --fixture
```

- **Rollback / Kill Switch:** Set `OBS_ENABLE_USGS=false` (or disable the Railway `*/10 * * * *` cron trigger) to stop upstream USGS polling without affecting stored archive rows or historical `/history` / `/summaries` reads.
