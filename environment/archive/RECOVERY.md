# WeatherLink Archive Operations, Cost & Recovery Guide (`#133`)

## Retention & Backup Policy (`#131`)

- **Retention:** Indefinite retention of permitted observations, interval revisions/corrections, and derived summaries.
- **Automated Daily Backups:** Railway PostgreSQL automated daily snapshots with 30-day recovery window (`obs_series`, `obs_revisions`, `obs_checkpoints`, `obs_summaries`).
- **Independent Monthly Town Backup:** Private encrypted Town-controlled object storage copy (`weather-history-<station>-YYYY-MM.{json,csv}` + SHA-256 manifest + logical SQL dump), readable independently of any active Davis WeatherLink subscription.
- **Restore Verification Cadence:** Quarterly restore rehearsal into a separate disposable database comparing row counts, SHA-256 digests, earliest timestamp, and sample queries.
- **Steward / Restore Owners:** Town of Provincetown Harbormaster (data steward) and appointed infrastructure/ops maintainer.

## Storage Growth & Cost Assumptions

- 2 archive sensors (`outdoor` + `barometer`) at 5-minute (`300s`) intervals = `576` rows/day (~`210,240` rows/year).
- Including JSONB values, revision metadata, and B-tree indexes (`~1.5 KB/row`), 10 years of WeatherLink archive history is ~`3.1 GB`, well within Railway Hobby/Pro PostgreSQL volume budgets (~USD 5–15/month depending on Railway plan and backup storage).
- Monthly public CSV + JSON export bundles total `< 25 MB/year` in private/CDN object storage (`< USD 1/month`).

## Scheduled Jobs & Backfill Handoff (`#135`)

1. **Initial Backfill (`cli.mjs --mode=backfill`):** Queries `DavisWeatherLinkClient.getHistoric(startIso, endIso)` in `<= 24h` (`86400s`) windows with persisted checkpoints (`weatherlink-backfill-<station>`). Preserves Davis interval-end semantics `(observed_at - interval_s, observed_at]` and actual `arch_int` duration (including `300s` and `900s`). If historic endpoints return HTTP 401/403, marks earlier coverage unavailable without interrupting `#132` current snapshots.
2. **Hourly Overlap Reconciliation (`cli.mjs --mode=reconcile`):** Re-fetches the trailing 2 hours (`7200s`), preserves `first_retrieved_at`, increments `revision_num` on changed content with newer `provider_revised_at`, and leaves `affected_ranges` for `#134` summary rebuilds.
3. **Nightly Gap Audit (`cli.mjs --mode=gap-audit`):** Classifies recoverable short upstream gaps vs unrecoverable horizon gaps (`> 30` days).
4. **Live Comparison Step (`#135`):** Compare one authorized Davis historic day against the Town archive and CSV/JSON export at matching UTC interval-end timestamps once credentials are attached.

## Clean Restore Procedure (Davis Offline)

1. Provision a clean PostgreSQL database or empty `ArchiveMemoryStore` and apply `#143` migrations.
2. Verify SHA-256 checksums on the monthly export manifest and encrypted Town backup bundle.
3. Run `ArchiveMemoryStore.restoreFromBackup(backup)` or `pg_restore` against the isolated target DB with upstream Davis polling disabled.
4. Confirm row count equality, earliest observation timestamp, revision history preservation (`first_retrieved_at`, `revision_num`), and sample `getHistoryRange` query output before pointing `#144` API workers at the restored database.
