# V4 Observations PostgreSQL Schema, Recovery & Cost Guide (`#143`)

## Architecture & Schema Overview

All V4 collectors (`#148` USGS backfill, `#150` USGS collector, `#132`/`#133` WeatherLink) write into a shared PostgreSQL 16 database separated by three roles (`#139`):

- `obs_migrate`: Owns DDL migrations (`obs_schema_migrations`, `obs_series`, `obs_revisions`, `obs_checkpoints`, `obs_locks`, `obs_summary_invalidation`, `obs_health_events`, `obs_summaries`, `obs_source_policies`).
- `obs_write`: Granted `SELECT, INSERT, UPDATE` on observation/summary/checkpoint/health tables (`DELETE` restricted to `obs_locks` lease release). Cannot drop tables or mutate schema.
- `obs_read`: Granted `SELECT` only for the `#144` HTTP read API. Cannot execute writes, transactions modifying data, or access restricted WeatherLink account/device fields.

### Idempotency, Revision Precedence & Summary Invalidation

- **Identity Key:** `(series_id, kind, observed_at, interval_s)` with unique partial index `WHERE is_accepted = TRUE`.
- **Content Hashing:** SHA-256 over canonical `values`, `units`, `quality`, `approval_status`, `qualifier`, `withdrawn`, `vertical_reference`, `mapping_version`, `window_start_at`, `window_end_at`, and `permitted_fields` — excluding `retrieved_at` and retry timestamps so repeated identical polls are zero-write no-ops preserving `first_retrieved_at`.
- **Revision & Out-of-Order Rules:** Incoming revisions only supersede the accepted row when `provider_revised_at >= existing.provider_revised_at` and canonical content changed. Older writers (`provider_revised_at < existing.provider_revised_at`) are ignored without overwriting newer state.
- **Withdrawals & Corrections:** Valid corrections and withdrawals (`is_withdrawn = TRUE`) deactivate the prior accepted row inside a serializing advisory transaction lock (`pg_advisory_xact_lock`), increment `revision_num`, and append a `pending` span to `obs_summary_invalidation` so `#134`/`#151` rebuilds affected periods.

## Migration Rollback Compatibility

- SQL migrations under `observations/storage/migrations/` are strictly **additive and forward-only** within major contract version `v1`.
- Never drop or rename active columns queried by existing API or worker containers in a single deployment step; run `python -B -m observations.storage.cli migrate` before rolling out new readers, and verify `rollback_check` confirms previous container releases remain readable after migration.
- Failed migrations execute inside explicit transactions so any SQL error rolls back completely without corrupting `obs_schema_migrations`.

## Backup, Restore & Verification

1. **Automated Daily Backups:** Railway PostgreSQL daily volume snapshots (30-day retention).
2. **Logical Custom-Format Dump:** `python -B -m observations.storage.cli backup --dsn "$OBS_DB_MIGRATE_URL" --out <backup-file>.dump` generates a `pg_dump --format=custom --no-owner --no-acl` archive and SHA-256 sidecar stored in private Town-controlled object storage.
3. **Isolated Restore Rehearsal (Quarterly & Before Releases):**
   ```bash
   python -B -m observations.storage.cli verify-restore \
     --dump <backup-file>.dump \
     --source-dsn "$OBS_DB_READ_URL" \
     --target-dsn "$OBS_RESTORE_DATABASE_URL" \
     --station usgs-macmillan \
     --start 2018-01-01T00:00:00Z \
     --end 2018-01-08T00:00:00Z
   ```
   `verify_restore_parity()` asserts exact equality of `obs_series`, `accepted_rows`, `withdrawn_rows`, `total_revisions`, `summaries`, coverage gaps, and sampled observation values.

## Storage & Query Cost Model at Observed Scale

- **USGS MacMillan (`USGS-420259070105600`):** 15-minute historical cadence (`2014-12-31`–`2026-10-27`) + 6-minute current cadence (`2026-10-27` onward) = ~`424,000` observations baseline + ~`87,600` rows/year (~`500 MB–850 MB` total including JSONB values, revision audit history, and B-tree indexes).
- **WeatherLink Harbor (`harbor-weather`):** 2 archive sensors at 5-minute intervals = ~`210,240` rows/year (~`320 MB/year`).
- **Query Indexing & Cost:** `idx_obs_revisions_latest` serves `DISTINCT ON (sensor)` `latest()` lookups in `< 2 ms`, and `idx_obs_revisions_range` serves paginated `(start, end]` UTC cursor slices without full-table scans. Total 10-year combined database footprint stays under `5 GB`, within standard Railway PostgreSQL volume tiers (est. USD 5–15/month).
