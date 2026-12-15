# USGS MacMillan Pier Observation Service Release Evidence (`#152`)

Independent release evidence for [`releases/supplements/v4-usgs-macmillan/2026-12-15.1.json`](../../../releases/supplements/v4-usgs-macmillan/2026-12-15.1.json), publishing approved USGS MacMillan Pier (`USGS-420259070105600`) service editions independently of Davis WeatherLink (`#135` / `#136`).

## 1. Steward Decision & Pinned Edition Lineage

Applies the approved steward policy from `#142` (`policy/usgs-macmillan.json`, `@provincetown-harbormaster`, `2026-12-15T05:33:27Z`) while keeping WeatherLink candidate editions (`harbor-weather`) metadata-only (`403 candidate_metadata_only`) and preserving NOAA `PVHM3` & CO-OPS `8446121` as independent `MLLW` (`1983-2001 NTDE`) references:

| Dataset ID | Approved Edition | Supersedes | Pinned Parents | Distribution URL |
| --- | --- | --- | --- | --- |
| `water.station-usgs-macmillan` | `2026-12-15.2` | `2026-12-15.1` | `[]` | `https://observations.provincetown-ma.gov/v1/environment/stations/usgs-macmillan` |
| `water.observed-usgs-macmillan` | `2026-12-15.2` | `2026-12-15.1` | `water.station-usgs-macmillan@2026-12-15.2` | `https://observations.provincetown-ma.gov/v1/environment/stations/usgs-macmillan/latest` |
| `water.history-usgs-macmillan` | `2026-12-15.2` | `2026-12-15.1` | `water.station-usgs-macmillan@2026-12-15.2` | `https://observations.provincetown-ma.gov/v1/environment/stations/usgs-macmillan/history` |
| `water.summary-usgs-macmillan` | `2026-12-15.1` | `null` | `station@2026-12-15.2`, `history@2026-12-15.2` | `https://observations.provincetown-ma.gov/v1/environment/stations/usgs-macmillan/summaries` |

## 2. Live API Parity, Daily Extrema & Full Archive Restore Evidence

Verified end-to-end against PostgreSQL 16 (`423,786` accepted rows, `0` withdrawn) and live USGS OGC API responses:

- **Jan 2–7, 2018 Storm API Parity (`2018-01-02T00:00:00Z .. 2018-01-07T23:59:59Z`):** `/v1/environment/stations/usgs-macmillan/history` paginated reads matched live USGS OGC Continuous API across all readings (`0` mismatches).
- **Recent Day API Parity (`2026-12-14T00:00:00Z .. 2026-12-14T23:59:59Z`):** 6-minute observations matched live USGS OGC responses (`0` mismatches).
- **Verified Daily Observed Extrema (`ft NAVD88`, `America/New_York`):**

| Eastern Date | Observed / Expected | Max (`ft NAVD88`) & UTC | Min (`ft NAVD88`) & UTC | Range (`ft`) | Quality |
| --- | --- | --- | --- | --- | --- |
| `2018-01-04` (blizzard storm) | `96 / 96` (15m) | `9.77` at `2018-01-04T17:45:00Z` | `-5.49` at `2018-01-04T11:15:00Z` | `15.26` | `ok` |
| `2026-10-27` (15m -> 6m shift) | `132 / 149` (mixed) | `5.02` at `2026-10-27T04:15:00Z` | `-5.73` at `2026-10-27T22:48:00Z` | `10.75` | `provisional` |
| `2026-11-01` (fall-back DST 25h) | `250 / 250` (6m) | `4.94` at `2026-11-01T21:06:00Z` | `-5.01` at `2026-11-02T03:30:00Z` | `9.95` | `provisional` |
| `2026-12-14` (recent day) | `240 / 240` (6m) | `4.04` at `2026-12-14T19:48:00Z` | `-3.81` at `2026-12-15T01:42:00Z` | `7.85` | `provisional` |

- **Full PostgreSQL Backup & Isolated Restore Parity (`pg_dump` -> `pg_restore`):**
  - Custom backup dump size: `22,538,935` bytes (~21.5 MiB), SHA-256 `b5dd6fa80e2f0ed3450379011dfb181713fe0f1435a0c1e33d7c502767ea540a`.
  - Isolated target DB parity verified (`parity_ok: true`, `423,786` accepted rows, `577` Jan 2018 storm sample rows, exact coverage match).
- **Access Control, Offline & Expiry Guarantees:** Restricted datasets return `403 access_restricted` even by direct URL; pending `harbor-weather` stays unavailable (`403 candidate_metadata_only`); during USGS upstream outage, `/latest` retains last good reading and expires cleanly `1200s` after `observed_at`, while `/history`, `/summaries`, and CSV `/exports` (`X-Content-SHA256`) continue serving archived data.

## 3. Ownership, Cost & Independent Rollback

- **Owners:** Town of Provincetown Harbormaster (`@provincetown-harbormaster`, steward approval & live Railway activation authorization) and Catalog Maintainer (`@petergene`, schema/runtime/backup operations).
- **Estimated Operating Cost:** `~\$10–\$20/month` on Railway Pro (`obs_usgs_backfill` archive ~314 MiB + compressed daily backups ~21.5 MiB + short-lived cron executions + read-only API container).
- **Railway Live Activation Handoff:** Live production provisioning in Railway (`data-catalog` project currently has only an empty `production` environment) awaits release-owner confirmation of staging/production billing authorization per `docs/operations/railway-verification.md`.
- **Independent Rollback:** Remove `v4-usgs-macmillan` from `browser/build.py` `--supplement` args (returning browser bundle cleanly to V1 `79` logical datasets / `80` editions with `observations.enabled: false`), revert `OBS_ENABLE_USGS=false` on Railway cron workers, and roll API policy back to candidate edition without losing any PostgreSQL history or altering V1 or WeatherLink records.
