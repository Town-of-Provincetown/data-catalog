# V4 Observations & History Closeout Verification (`#153`)

Cross-station verification and milestone closeout report for **Milestone #4 (`V4 — Observations and history`)**, uniting the independently releasable **USGS MacMillan Pier** service (`#152`) and the candidate metadata-only **Davis WeatherLink** integration (`#135`) without altering frozen V1 (`v1.0.0`, `releases/v1/index.json` SHA-256 `b271f083aa2c37adfce920764b4778e31dab6a93579ea6a2851fc96fdcf99633`).

---

## 1. Cross-Station Storm Replay Proof

The reference workflow [`replay_storm_from_catalog`](../../observations/examples/storm_replay.py) starts solely from catalog station discovery (`/v1/environment/stations/{station}`), follows discovered `latest`, paginated `history`, and `summaries` links with zero upstream provider calls during replay, keeps datums strictly separated, and preserves gaps, revisions, and quality flags across normal, upstream-outage, expired-reading, and offline-archive modes:

- **Jan 2–7, 2018 Blizzard Storm Window (`2018-01-02T00:00:00Z .. 2018-01-07T23:59:59Z`, 15-minute native cadence):**
  - **USGS MacMillan Pier (`usgs-macmillan`, `water.history-usgs-macmillan@2026-12-15.2`, `ft NAVD88`):** `576` `(start, end]` rows (`577` inclusive from `2018-01-02T00:00:00Z`) matching live USGS OGC API responses row-for-row against both primary (`obs_usgs_backfill`) and isolated `pg_restore` PostgreSQL databases (6-day peak `9.77 ft`, trough `-7.83 ft NAVD88`, range `17.60 ft`); `2018-01-04` Eastern daily peak **`9.77 ft NAVD88`** (`2018-01-04T17:45:00Z` / `2018-01-04 12:45 EST (-05:00)`), trough **`-5.49 ft NAVD88`** (`2018-01-04T11:15:00Z` / `2018-01-04 06:15 EST (-05:00)`), observed range **`15.26 ft`**.
  - **Davis WeatherLink (`harbor-weather`, `weather.*-harbor@2026-12-15.1`):** Candidate metadata-only (`403 candidate_metadata_only` on `/latest` and `/history`); synthetic fixture interval alignment verifies `(observed_at, interval_s)` deduplication (`no_duplicate_rainfall`), DST Eastern labels, and explicit `synthetic: true` / `synthetic_fixture_only` provenance tagging.
- **Recent Live Public Verification (`2026-12-14 .. 2026-12-15`):**
  - **USGS `USGS-420259070105600`:** Live OGC read `2026-12-15T06:48:00Z` = `2.7 ft NAVD88` (`Provisional`, `expires_at=07:08:00Z`), full `2026-12-14` Eastern day `240/240` intervals (`max 4.04`, `min -3.81 ft NAVD88`, `range 7.85 ft`), full 12-year archive `423,786` rows (`pg_dump` `22,538,935` bytes, SHA-256 `b5dd6fa80e2f0ed3450379011dfb181713fe0f1435a0c1e33d7c502767ea540a`).
  - **NWS `KPVC` (Provincetown Municipal Airport):** Live observation `2026-12-15T05:10:00Z` = `15.0 degC` (`59.0 degF`, HTTP `200`).
  - **NOAA NWPS `PVHM3`:** Live gauge/forecast reference `2026-12-15T06:24:00Z` = `7.86 ft MLLW` (`no_flooding`, datum `MLLW`, HTTP `200`).
  - **NOAA CO-OPS `8446121` Astronomical Predictions:** Live `2026-12-14T07:06Z .. 2026-12-15T07:06Z` = `241` points (`8.159 -> 7.623 ft MLLW`, 1983-2001 NTDE, HTTP `200`).

---

## 2. Datum, Access & Failure-Mode Guarantees

- **Strict Datum Separation:** `water.*-usgs-macmillan` strictly reports native **`ft NAVD88`** (`conversion_applied: false`), while `NOAA PVHM3` and `CO-OPS 8446121` remain strictly **`ft MLLW` (1983-2001 NTDE)**. Per steward policy `#142`, no implicit `NAVD88 -> MLLW` offset or NWS flood threshold overlay is injected.
- **No Fabricated Points or Mislabeled Forecasts:** Missing timestamps produce `null` for that station on the shared UTC timeline; forecasts (`noaa_pvhm3_mllw`) and astronomical predictions (`coops_8446121_astro_mllw`) preserve distinct `data_kind` labels and never mix into observed summary statistics.
- **Outage, Expiry & Offline Resilience:** When USGS upstream fails (`503`) past `expires_at` (`observed_at + 1200s`), `/latest` surfaces `status: "stale"`, `upstream_offline: true`, and read-time `age_seconds`, while `/history`, `/summaries`, and `/exports` (`X-Content-SHA256`) continue serving archived PostgreSQL rows with zero upstream traffic.
- **Restricted Data & Direct-URL Enforcement:** `staff-only` / `restricted` datasets and fields (`did`, `lsid`, `tx_id`, `station_id`, `battery_status`, `rx_state`, credentials) return `403 access_restricted` even on direct URLs; unapproved `harbor-weather` data routes return `403 candidate_metadata_only`.

---

## 3. Steward Decisions & External Authorization Gates

| Area | Decision / Gate Status | Owner & Disposition |
| --- | --- | --- |
| **USGS MacMillan Pier (`#142`, `#152`)** | **Approved & Published** | `@provincetown-harbormaster` approved (`2026-12-15T05:33:27Z`) indefinite retention and public publication in native `ft NAVD88` (`v4-usgs-macmillan@2026-12-15.1`). Live Railway activation awaits billing authorization below. |
| **Davis WeatherLink (`#131`, `#135`)** | **External Credential & Terms Gate** | `@provincetown-harbormaster` decided (`2026-12-15T05:36:30Z`) to hold `weather.*-harbor@2026-12-15.1` at `candidate` / `metadata` (`status: "draft"` supplement) until `WEATHERLINK_API_KEY`, `WEATHERLINK_API_SECRET`, `WEATHERLINK_STATION_ID`, and Davis terms review are provided. Synthetic fixture suites validate interfaces only and **do not claim live Davis API parity**. |
| **Direct Local WeatherLink Pilot (`#136`)** | **Closed `No-Go (pilot-not-run)`** | Evaluated per `environment/local/PILOT_REPORT.md`; blocked by absent hardware/credentials and unnecessary given direct Davis v2 API telemetry; gated off (`OBS_ENABLE_WEATHERLINK_LOCAL=false`). |
| **Railway Cloud Deployment (`#147`)** | **External Infrastructure & Billing Gate** | `data-catalog` Railway project currently has only an empty `production` environment (`0` services); Docker builds, local PostgreSQL 16 backup/restore parity, and kill switches passed (`docs/operations/railway-verification.md`), awaiting release-owner provisioning authorization. |

---

## 4. Service Inventory, Costs & Independent Rollback

- **Enabled Public Discovery Service (`v4-usgs-macmillan@2026-12-15.1`):** `water.{station,observed,history}-usgs-macmillan@2026-12-15.2` + `water.summary-usgs-macmillan@2026-12-15.1` (resolving `87` catalog records; live execution gated on Railway environment setup).
- **Held Candidate / Disabled Services:** `weather.*-harbor@2026-12-15.1` (`candidate`/`metadata` in `v4-weatherlink-harbor@2026-12-15.1` draft supplement; `OBS_ENABLE_WEATHERLINK=false`), local collector (`OBS_ENABLE_WEATHERLINK_LOCAL=false`), and `restricted`/`staff-only` telemetry fields (`403 access_restricted`).
- **Owners & Monitoring:** Steward `@provincetown-harbormaster`; Catalog & Operations Maintainer `@petergene`; health evaluation (`observations/health/`, `observations/monitoring_policy.json`) alerts on `stale`, `provider_failure`, `missed_schedule`, and coverage gaps.
- **Estimated Operating Cost:** `~$10–$20/month` on Railway Pro for full USGS 12-year archive (`~314 MiB`), daily compressed `pg_dump` backups (`~21.5 MiB`), 10-minute/nightly cron runs, and read-only API container; `~$2–$5/month` incremental once Davis WeatherLink is activated.
- **Independent Rollback:**
  - **Roll back WeatherLink only:** Set `OBS_ENABLE_WEATHERLINK=false` and build `browser/build.py` with only `--supplement releases/supplements/v4-usgs-macmillan/2026-12-15.1.json` (`87` records).
  - **Roll back USGS only:** Set `OBS_ENABLE_USGS=false` and exclude `v4-usgs-macmillan` from `--supplement`.
  - **Roll back all V4 supplements to V1 baseline:** Omit all `--supplement` flags (`79` logical datasets / `80` editions, `observations.enabled: false`, `releases/v1/index.json` SHA-256 unchanged, zero PostgreSQL data lost).

---

## 5. Complete Milestone #4 Issue & PR Ledger

| Issue | Merged PR | Production Commit | Scope Delivered |
| --- | --- | --- | --- |
| `#142` | `#157` | `0f03e85` | Steward policy for USGS MacMillan Pier (`ft NAVD88`) |
| `#138` | `#159` | `f103bf3` | Canonical observation format, schemas, fixtures, conformance tests |
| `#131` | `#160` | `eaa7684` | WeatherLink station policy, field dictionary, candidate records |
| `#139` | `#161` | `7d86ea2` | Railway API & scheduled worker runtime packaging |
| `#140` | `#162` | `dad63a9` | Immutable catalog supplement validator & `--frozen-v1` check |
| `#141` | `#164` | `a9e5831` | USGS gauge registration & verified OGC importer |
| `#132` | `#165` | `acac24a` | WeatherLink 5-minute current collector & latest handler |
| `#133` | `#166` | `0c06bb4` | WeatherLink historic archive backfill, exports & recovery guide |
| `#134` | `#167` | `e171c11` | WeatherLink hourly/daily/monthly summaries aggregator |
| `#143` | `#168` | `7b4866f` | PostgreSQL storage schema, migrations, backup & restore parity |
| `#144` | `#169` | `b6dee34` | Read-only Observation API router, redaction & rate limits |
| `#145` | `#170` | `d80b396` | Observation health monitoring policy & persisted event evaluation |
| `#146` | `#171` | `f953f5a` | Catalog browser station views, supplement support, DST/datum UI |
| `#148` | `#172` | `eec20ea` | USGS 12-year backfill (`423,786` rows) & revision reconciliation |
| `#150` | `#173` | `b6bbaf9` | USGS 10-minute current collector, health events & live check |
| `#151` | `#174` | `bcfec9b` | USGS daily high/low/range summaries & DST/cadence shift math |
| `#147` | `#176` | `5066399` | Isolated Railway runtime, Docker, backup/restore & rollback test |
| `#136` | `#177` | `f82b539` | Direct local WeatherLink pilot evaluation (`No-Go`) |
| `#152` | `#178` | `2b46a51` | Approved USGS V4 supplement (`87` records), API & full restore parity |
| `#135` | `#180` | `c5c374f` | Candidate WeatherLink supplement (`84` records), lifecycle & storm replay |
| `#153` | Final PR | This closeout | Cross-station storm replay, verification tests & V4 closeout docs |
