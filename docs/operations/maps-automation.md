# V5 Map Automated Builds, Publication, Monitoring, Cost Reporting & Rollback (`#192`)

This runbook documents the automated build, pre-publish verification gate, atomic publication, telemetry, projected monthly cost reporting, alert handling, retention cleanup, and verified rollback procedures for Town of Provincetown V5 map assets (`Town-of-Provincetown/data-catalog#192`).

- **Town CI/CD Standard Inspected:** `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` at commit `254d9311dbfbb85ebca122212c7dde254df65996` (approved December 15, 2026).
- **Applicable Level & Release Route:** **Level 3 · GA (Data Catalog exception)** — scoped `catalog/192-map-automation` pull request branched from `origin/production` targeting `production`, passing all five required catalog checks (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`) plus unit, integration, and 4-tier E2E verification.
- **Owner Authorization (2026-12-16, Decisions Q1a, Q2 & Q3a):** Scoped `production` PR delivery (`Q1a`), merged publication protection (`#137` / `#179`, `Q2`), and live Railway provisioning & zero-disruption drills inside Railway project `data-catalog` (`Q3a`) are authorized.

---

## 1. Architecture, Least-Privilege Isolation & Untouched Infrastructure

Map automation runs entirely inside Railway project `data-catalog` (`environment: production`, compute region `us-east4-eqdc4a`, bucket region `iad`) under partial IaC scope `export const partial = "maps";` in `deploy/railway/maps/.railway/railway.ts`.

### Service Matrix

| Service | Schedule (UTC) | Container Image | Bucket Access | Public Domain | `map-restricted` | `RAILWAY_API_TOKEN` |
| --- | --- | --- | --- | --- | --- | --- |
| **`maps-delivery`** *(untouched `#190`)* | Always-on HTTP | `deploy/railway/maps/Dockerfile` *(pure stdlib)* | `map-published` **RO only** | Yes (`maps-delivery-production.up.railway.app`) | **DENIED** | **NONE** |
| **`maps-builder`** *(new `#192`)* | `15 4 * * *` (daily 04:15 UTC) + manual | `deploy/railway/maps/Dockerfile.pipeline` (`USER 65534:65534`) | `map-candidates` R/W + `map-published` R/W | **NONE (private)** | **DENIED** (fail-fast) | **NONE** |
| **`maps-monitor`** *(new `#192`)* | `10,40 * * * *` (every 30 min) + manual | `deploy/railway/maps/Dockerfile.pipeline` (`USER 65534:65534`) | `map-published` **RO only** (`READ_ONLY_*`) | **NONE (private)** | **DENIED** (fail-fast) | **NONE** |

### Strict Isolation Guarantees

1. **Zero GitHub Pages or V1 Catalog Impact:** Map builds and failures execute strictly inside Railway against `map-candidates` and `map-published`. They never write to Git, never trigger `.github/workflows/catalog-pages.yml`, and never alter `releases/v1/**`, `schemas/v1/**`, `products/**`, `inventory/**`, or `browser/**`.
2. **Zero Interference with PR `#179` Services:** Because `deploy/railway/maps/.railway/railway.ts` declares `export const partial = "maps";` and explicit `PIPELINE_WATCH_PATTERNS`, `catalog-candidates`, `forecast-refresh`, `forecast-monitor`, and `catalog-health` are never modified or proposed for deletion.
3. **Zero `map-restricted` Access:** Both `TopologyConfig.for_builder_from_env()` (`maps-builder`) and `TopologyConfig.for_delivery_from_env()` (`maps-monitor`, `maps-delivery`) fail fast if any `MAPS_RESTRICTED_*` environment variable is present (even blank) or if candidate and published bucket names collide.
4. **Pure-Stdlib Coexistence:** `deploy/railway/maps/Dockerfile` (`maps-delivery`) remains 100% pure Python 3.12 stdlib with zero third-party packages. `maps/pipeline/**` lazily imports `maps.validate` inside validation functions so bare stdlib imports of `maps`, `maps.storage`, `maps.server`, and `maps.pipeline` always succeed.
5. **Large-Archive S3 Upload Timeout (`MAPS_S3_UPLOAD_TIMEOUT_SECONDS`):** `PipelineConfig.upload_timeout_seconds` defaults to **`300.0` seconds** (configurable via `MAPS_S3_UPLOAD_TIMEOUT_SECONDS` or `MAPS_UPLOAD_TIMEOUT_SECONDS`, validated strictly finite `> 0.0`) and is propagated directly to `S3V4Client(timeout_seconds=...)` for large PMTiles uploads (`10-120 MiB+`), while read probes default to `MAPS_S3_READ_TIMEOUT_SECONDS=60`.

---

## 2. Seven Pre-Publish Verification Gates & Atomic Promotion

Every candidate edition staged into `map-candidates` must pass **all seven gates** in `maps/pipeline/publish.py` before a single byte is promoted or `manifests/current.json` is modified:

1. **Gate 1 — Strict UTF-8 / JSON Parse & M1 `#191` Manifest Validation:** Rejects NUL bytes, duplicate JSON keys, `NaN`/`Infinity`, symlinks, schema errors, invalid WGS84 bounds, invalid EPSG codes (`pyproj`), missing vertical datums on elevation/depth layers, restricted/candidate/excluded catalog parents (such as `terrain.bathymetry-survey`), hosted `redistribution: prohibited` imagery (such as `imagery.aerial` and `imagery.satellite`), and private/PII content via `maps.validate.validate_manifest(manifest, catalog_root=...)`.
2. **Gate 2 — Zero External Runtime Dependency Gate:** Rejects any manifest asset URL (inspecting both raw and iteratively percent-decoded forms, case-insensitive) that references disallowed runtime hosts or endpoints (`code="pierkeeper_runtime_url"`).
3. **Gate 3 — Hosted Asset Completeness, Exact Size & SHA-256:** Verifies every `delivery_mode: "hosted"` asset exists in candidate storage with exact `size_bytes` and exact SHA-256 digest. Direct third-party references (`delivery_mode: "direct"`) are validated for rights and public HTTPS URLs without mirroring bytes into Railway Object Storage.
4. **Gate 4 — PMTiles v3 Binary Integrity:** For every `.pmtiles` / `format == "pmtiles"` asset, verifies archive length `>= 127` bytes, `PMTilesHeader.unpack` (`magic == b"PMTiles"`, `spec_version == 3`, valid enums and zoom range), section bounds, metadata JSON decoding, and `decode_directory` root and leaf directory integrity.
5. **Gate 5 — Immutability Guard (`#189`):** Before any write to `map-published`, refuses to overwrite an already-published edition manifest (`manifests/<edition>/manifest.json`) or overwrite an existing `editions/<asset_id>/<edition>/<filename>` key with different bytes. Identical shared immutable assets across newer manifests are reused only after full byte and SHA-256 verification.
6. **Gate 6 — Monotonic / Stale-Writer Guard (`#137`):** Compares `edition_sort_key(candidate_edition)` against the active edition in `manifests/current.json` and rejects any edition `<= active_edition` so a delayed or re-queued older build can never regress production.
7. **Gate 7 — Atomic Promotion Order (Zero Torn Reads):**
   1. Upload immutable hosted assets (`If-None-Match: *` in S3; `os.fsync` + POSIX create-only `os.link` locally).
   2. Upload immutable `manifests/<edition>/manifest.json` (`If-None-Match: *` in S3; `os.fsync` + POSIX create-only `os.link` locally).
   3. Write passing verification record (`manifests/history/<edition>.json` in S3; both `manifests/<edition>/verification.json` and `manifests/history/<edition>.json` locally) **before** switching traffic.
   4. Re-verify the monotonic guard and atomically swap `manifests/current.json` using conditional `If-Match: <current_etag>` (or `If-None-Match: *` on bootstrap) in S3 and `os.fsync` + `os.replace` under `fcntl.flock` on `manifests/.current.lock` locally. The pointer always emits **both** `manifest_path` (`/v1/maps/manifests/<edition>/manifest.json`) and `manifest_key` (`manifests/<edition>/manifest.json`) alongside `edition`, `manifest_sha256`, `previous_edition`, `rollback_edition`, `verified`, `updated_at`, and `updated_by`.

---

## 3. Running Scheduled & Manual Builds and Failed-Build Drills

### Scheduled & Manual Execution

- **Scheduled runs:** Railway executes `maps-builder` daily at `04:15 UTC` (`15 4 * * *`) and `maps-monitor` every 30 minutes (`10,40 * * * *`) with `restartPolicyType: "NEVER"` so Railway skips overlapping runs and never triggers restart storms on failure.
- **Manual on-demand run:**
  ```bash
  # Trigger an isolated run via Railway CLI (or Railway GraphQL deploymentInstanceExecutionCreate)
  railway cron run --project data-catalog --environment production --service maps-builder
  railway cron run --project data-catalog --environment production --service maps-monitor
  ```
- **Local / CI CLI usage (`python3.12 -B -m maps.pipeline`):**
  - Exits **`0`** with structured JSON on stdout when all gates succeed.
  - Exits **`1`** with secret-redacted structured JSON on stderr for any gate, guard, configuration, or argument rejection (never exit code `2`, never argparse usage dumps, never raw Python tracebacks).

### Failed-Build Injection Drill

Rehearse failed builds without risking production by running `run_failed_build_drill` or staging with `--inject-failure <mode>` (`build_error`, `corrupt_checksum`, `missing_asset`, `truncated_pmtiles`, `restricted_parent`, `prohibited_hosted`, `pierkeeper_url`, `invalid_manifest`):

```bash
python3.12 -B -m maps.pipeline stage \
  --candidate-dir /tmp/maps-drill/candidates \
  --manifest /tmp/maps-drill/manifest.json \
  --artifact nautical.drill=/tmp/maps-drill/chart.pmtiles \
  --build-id drill-fail-1 \
  --inject-failure corrupt_checksum

# Expected: exit code 1, JSON rejection on stderr, zero writes to published/manifests/current.json
python3.12 -B -m maps.pipeline publish \
  --candidate-dir /tmp/maps-drill/candidates \
  --published-dir /tmp/maps-drill/published \
  --manifest /tmp/maps-drill/candidates/builds/drill-fail-1/manifests/2026-12-16.2/manifest.json \
  --catalog-root .
```

Every injected failure aborts cleanly in isolation while the prior edition remains bit-for-bit unchanged and continuously readable via HTTP `200`/`206` from `maps-delivery`.

---

## 4. Verified Rollback Procedure (Town CI/CD Automatic Recovery Conditions)

Per `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` (`254d9311dbfbb85ebca122212c7dde254df65996`), on a production failure: record the failure, pause further releases, alert the maintainer, and verify the prior release in place if still serving. Otherwise automatic or scripted rollback is permitted **only when all three conditions hold simultaneously** (all three are enforced in code by `maps/pipeline/rollback.py`):

1. **Condition 1 (Recorded Passing Verification):** The target prior edition must have a recorded passing verification (`passed: true` and matching `edition`) in `manifests/history/<target_edition>.json` (S3) or `manifests/<target_edition>/verification.json` / `manifests/history/<target_edition>.json` (local).
2. **Condition 2 (Manifest, Schema & Asset Integrity):** The target edition's immutable `manifests/<target_edition>/manifest.json` must validate cleanly, and every `delivery_mode: "hosted"` asset must exist in `map-published` with exact `size_bytes`, exact SHA-256 digest, and valid PMTiles v3 header/directory structure.
3. **Condition 3 (Never Overwrite a Newer Deployment):** Immediately before replacing `manifests/current.json`, confirm that the failed edition (`--expected-current`) is still the live active edition (and match its strong `ETag` via S3 `If-Match`). If a newer deployment has already succeeded, rollback refuses with exit code `1` (`code="rollback_current_mismatch"` or `"concurrent_pointer_conflict"`).

If any condition is unknown or false, stop automatic recovery and escalate to the maintainer.

### Operator Rollback Command & Post-Recovery Verification

```bash
# 1. Pause scheduled builder runs if investigating a systemic fault (clear cronSchedule in Railway)
# 2. Execute verified atomic rollback
python3.12 -B -m maps.pipeline rollback \
  --backend s3 \
  --to-edition 2026-12-16.1 \
  --expected-current 2026-12-16.2

# 3. Repeat production HTTP Range/CORS verification against maps-delivery
python3.12 -B -m maps.pipeline verify \
  --base-url "https://maps-delivery-production.up.railway.app" \
  --edition 2026-12-16.1
```

Record the restored edition, verification output, and failure cause while leaving the failed build's report marked failed in `map-candidates`.

---

## 5. Retention Cleanup Policy & Shared-Asset Protection

Retention cleanup (`maps/pipeline/retention.py`, CLI `cleanup` / `retention`) prunes unreferenced historical editions and expired candidate staging objects without disrupting active serving or rollback readiness:

| Zone | Retention Policy | Hard Protections |
| --- | --- | --- |
| **`map-published`** | Default `retain=3` newest editions in production (`MAPS_RETAIN_EDITIONS=3`; caller-configurable `>= 1` for drills). | **Always protects:** `active_edition`, `previous_edition`, and `rollback_edition` from `manifests/current.json`, any explicit `--protect` editions, the newest `retain` editions chronologically (`YYYY-MM-DD.N`), and **every `editions/...` asset key referenced by any retained manifest** (preventing deletion of shared assets reused across editions). **Never deletes `manifests/current.json`**, even when `allow_retention_delete=True`. |
| **`map-candidates`** | `builds/` expired after **14 days** (`MAPS_CANDIDATE_EXPIRY_DAYS=14`); `tmp/` expired after **3 days** (`MAPS_TMP_EXPIRY_DAYS=3`). | Enforced both by Railway bucket `expiryRules` and by `apply_retention_s3` / `apply_retention`. Failed build reports remain inspectable for 14 days. |
| **`map-restricted`** | Permanent Town archival retention; never touched by automation. | Zero lifecycle expiry; zero credentials attached to `maps-builder` or `maps-monitor`. |

```bash
# Dry-run first, then execute retention cleanup
python3.12 -B -m maps.pipeline retention --backend s3 --retain 3 --dry-run
python3.12 -B -m maps.pipeline retention --backend s3 --retain 3
```

---

## 6. Metrics, Transfer Volume & Projected Monthly Cost Reporting

`verify_published`, `collect_release_metrics`, and `maps-monitor` emit deterministic JSON telemetry combining live measurements with `maps.storage.cost` (`estimate_monthly_cost` and `fixture_cost_report`, December 2026 Railway rates: `$0.015/GB-mo` storage, `$0.00` S3 ops, `$0.00/GB` bucket egress, `$0.05/GB` service egress, `$10/GB-mo` RAM, `$20/vCPU-mo` CPU, `$20/mo` Pro included credit):

- **Durations:** `build_duration_s`, `verify_duration_s`, `duration_s` (non-negative seconds).
- **Failures & Health:** `ok`, `passed`, `failure_count`, `failures`, per-endpoint checks (`/healthz`, `current.json`, edition manifest, PMTiles `206` Range header & root directory).
- **Asset Sizes & Storage by Zone:** `asset_count`, `total_size_bytes`, `asset_sizes_bytes`, `storage_bytes_by_zone` (`map-published`, `map-candidates`, `map-restricted`).
- **Transfer Volume:** `uploaded_bytes`, `verified_bytes`, `served_bytes`, `transfer_bytes`.
- **Projected Monthly Cost:** `projected_monthly_cost_usd`, `projected_monthly_egress_gb`, and itemized `cost_breakdown` (`monthly_projection` + `measured_fixture`).

### Out-of-Band Operator Railway Telemetry

Container services (`maps-builder`, `maps-monitor`, `maps-delivery`) never hold `RAILWAY_API_TOKEN`. Maintainers can pull project-wide Railway GraphQL billing projections (`estimatedUsage`, `usage`, `httpMetricsGroupedByStatus`, `bucketInstanceDetails`, `deploymentInstanceExecutions`) out-of-band from an operator shell:

```bash
python3.12 -B -m maps.pipeline report \
  --railway \
  --project-id fc8ed281-ca3d-4d88-bb30-27974c2c5df2 \
  --environment-id d0c1bbbd-6563-4211-8eec-a29b9abdec84 \
  --days 7
```

---

## 7. Alert Handling, Escalation & Ownership

`maps-monitor` runs every 30 minutes (`10,40 * * * *`), logs single-line secret-redacted JSON, evaluates `AlertPolicy`, optionally dispatches to a strictly validated public HTTPS webhook (`MAPS_ALERT_WEBHOOK_URL`), and exits **`0`** on `ok`/`warning` or **`1`** on `critical` (causing Railway to record a `CRASHED` cron execution and send native Railway failure alerts).

### Alert Thresholds & Response Matrix

| Alert Code | Condition / Threshold | Severity | Primary Owner | Response Playbook |
| --- | --- | --- | --- | --- |
| `delivery_or_manifest_unhealthy` | `/healthz != 200`, `current.json` unreadable or invalid, edition manifest mismatch, or PMTiles `Range: bytes=0-126` fails `206` | **critical** (exit `1`) | `@provincetown-harbormaster` (backup `@petergene`) | 1. Inspect `maps-delivery` logs and recent `manifests/current.json` update.<br>2. Confirm whether `maps-delivery` service deployment or edition data failed.<br>3. Roll back service deployment in Railway OR execute verified `maps.pipeline rollback` to prior verified edition.<br>4. Re-run `maps.pipeline verify` and confirm `ok: true`. |
| `build_failure` | Single isolated build or pre-publish gate failure (previous release intact) | **warning** (exit `0`) | `@provincetown-harbormaster` | Inspect redacted failure report in `map-candidates/builds/<build_id>/reports/failure-report.json`. Confirm previous edition remains served cleanly; fix upstream input before next scheduled run. |
| `consecutive_build_failures` | `>= 2` consecutive `maps-builder` failures (`MAPS_ALERT_CONSECUTIVE_FAILURES=2`) | **critical** (exit `1`) | `@provincetown-harbormaster` (escalate `@petergene`) | Pause scheduled runs if upstream source is broken, triage validation/checksum error, open tracking issue, and verify live edition freshness. |
| `build_overdue` | Last successful build age `> 2x` daily interval (`> 48h`) | **warning** (exit `0`) | `@provincetown-harbormaster` | Check Railway `maps-builder` cron execution history (`SKIPPED`/`CRASHED`); run manual cron check. |
| `monitor_overdue` | Last monitor sweep age `> 2x` 30-minute interval (`> 60m`) | **warning** (exit `0`) | `@provincetown-harbormaster` | Check Railway `maps-monitor` cron schedule and container build logs; execute manual sweep. |
| `monthly_cost_warning` / `monthly_cost_critical` | Projected monthly cost `>= $15.00` (**warning**) or `>= $20.00` Pro included credit (**critical**) | **warning** / **critical** | `@petergene` (notify `@provincetown-harbormaster`) | Run out-of-band `report --railway` and `retention --dry-run`; review delivery egress (`httpMetricsGroupedByStatus`) and prune unreferenced historical editions. |
| `monthly_egress_warning` / `monthly_egress_cdn_trigger` | Projected monthly delivery egress `>= 80 GB/mo` (**warning**) or `>= 100 GB/mo` (**critical**) | **warning** / **critical** | `@petergene` | Evaluate placing a public CDN edge cache (such as Cloudflare) in front of `maps-delivery` (matching `docs/operations/maps-storage.md` Section 7). |

### Webhook Security, Redaction & Drill Suppression

- **SSRF & Transport Hardening:** `validate_alert_webhook_url()` requires `https://` and a public FQDN or global IP address; plaintext HTTP, embedded userinfo credentials, loopback, RFC1918 private networks, link-local metadata endpoints, and internal host suffixes (`.local`, `.internal`, `.lan`, `.localhost`) are rejected with `PipelineConfigError`.
- **Secret Scrubbing:** All logs, CLI stderr errors, candidate reports, and outbound webhook bodies pass through `redact_secrets()` / `redact_obj()` (scrubbing AWS/Tigris keys, tokens, authorization headers, URL userinfo, and local paths).
- **Non-Blocking Delivery:** Webhook transport errors are recorded in the monitor report (`webhook.dispatched = false`) and never crash rollback or monitoring state persistence.
- **Drill Suppression:** Passing `--drill` or `--simulated-failure` sets `drill: true` / `simulated_failure: true` and suppresses external webhook paging (`webhook.suppressed = true`) so rehearsals never page operators.

---

## 8. Known Limitations

1. **Single-PUT S3 Uploads & Large-Archive Memory/Timeout Guidance:** `maps.storage.s3v4.S3V4Client.put_object` uses single-request S3 `PutObject` (subject to the `5 GiB` S3/Tigris single-PUT limit) and hashes the request payload in memory for AWS SigV4 signing. To keep memory bounded for multi-hundred-MiB archives such as the `~300 MiB` Protomaps New England basemap (`#194`), `maps/pipeline/` streams SHA-256 verification and local file staging/promotion in 64 KiB chunks, validates PMTiles v3 headers and directories via bounded range reads (never loading tile data for header checks), and loads/uploads **one hosted asset at a time** during S3 promotion rather than holding all assets in memory concurrently. `MAPS_S3_UPLOAD_TIMEOUT_SECONDS` defaults to `300` seconds and accepts generous operator overrides (for example `1800` or `3600` seconds, with no low upper cap) so slower links complete cleanly. Multi-gigabyte rasters exceeding single-container RAM limits would require S3 multipart uploads in a future revision.
2. **Asynchronous Railway Bucket Billing Counters:** Railway GraphQL `bucketInstanceDetails` (`objectCount`, `sizeBytes`) updates asynchronously after object deletes, whereas S3 `ListObjectsV2` (used by `maps.pipeline.retention` and `verify`) is strongly consistent.
3. **No Native S3 Object Versioning or WORM Lock on Railway Buckets:** Immutability relies on `If-None-Match: *` enforcement in `ScopedObjectStore.put_immutable()`, least-privilege `READ_ONLY_*` credentials on `maps-delivery` and `maps-monitor`, and explicit `allow_retention_delete=True` opt-in for retention cleanup.
4. **No Automated Bucket Snapshots Beyond Railway's 52-Hour Deleted-Bucket Window:** Recovery relies on immutable retained editions in `map-published`, reproducible builds from pinned upstream sources, and off-Railway archival copies of restricted source deliveries.
