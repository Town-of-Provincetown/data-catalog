# V5 Map Object Storage Topology, Security, Recovery & Cost Model (`#189`)

This runbook specifies the three-bucket Railway Object Storage topology, strict object key naming grammar, least-privilege scoped credentials, credential rotation, retention rules, isolated edition restoration, and cost model for the Town of Provincetown V5 map assets (`#189`).

- **Town CI/CD Standard Inspected:** `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` at commit `254d9311dbfbb85ebca122212c7dde254df65996` (approved December 15, 2026).
- **Applicable Level & Release Route:** **Level 3 · GA (Data Catalog exception)** — scoped `catalog/<issue>-<short-name>` pull requests branched from `origin/production` targeting `production`, passing all five required catalog checks (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`).
- **Owner Authorization (2026-12-16, Decisions Q1a & Q3a):** Live Railway Object Storage bucket provisioning (`map-candidates`, `map-published`, `map-restricted` in Railway project `data-catalog`, environment `production`, region `iad`) and scoped `production` PR delivery are **authorized and verified live** (see Section 6 below). All existing Town infrastructure (`catalog-candidates` and PR `#179` cron workers) remains strictly untouched.

---

## 1. Scope & Untouched Town Infrastructure

This subsystem manages **only** the V5 map object storage buckets and delivery service declared under `deploy/railway/maps/.railway/railway.ts` (`export const partial = "maps";`) inside the shared `data-catalog` Railway project (`us-east4-eqdc4a` / bucket region `iad`).

The following existing Town infrastructure remains strictly **untouched**:
- Frozen V1 Data Catalog release (`releases/v1/**`, `schemas/v1/**`, frozen `2026-12-14.1` records, and GitHub Pages builds).
- PR `#179` catalog schedule bucket (`catalog-candidates`) and cron workers (`forecast-monitor`, `forecast-refresh`, `catalog-health`).
- V4 Observation API, PostgreSQL database, and collector workers (`deploy/railway/observations/**`).
- Sibling Town Railway projects (`lex`, `digital-twin`, `pierkeeper`).
- Prohibited-redistribution third-party imagery (`imagery.aerial` MassGIS 2023 and `imagery.satellite` NASA GIBS/EOX) is **never** mirrored into Railway Object Storage; manifests declare `delivery_mode: "direct"` and point directly to upstream endpoints.

---

## 2. Three-Bucket Topology, Naming Grammar & Immutability

Map storage separates candidate staging, public immutable editions, and steward-only restricted archives into **three separate Railway S3-compatible buckets** (enforced at both the Railway credential layer and the Python `maps.storage` layer):

| Bucket Display Name | `BucketZone` Enum | Purpose | Key Grammar | Immutability & Concurrency |
| --- | --- | --- | --- | --- |
| **`map-candidates`** | `CANDIDATES` | Isolated build outputs, QA reports, and short-lived scratch files. Never exposed publicly. | `builds/<build_id>/editions/<asset_id>/<edition>/<filename>`<br>`builds/<build_id>/manifests/<edition>/manifest.json`<br>`builds/<build_id>/reports/<filename>`<br>`tmp/<build_id>/<filename>` | Mutable per build; auto-expired by Railway lifecycle rules (`builds/` 14 days, `tmp/` 3 days). |
| **`map-published`** | `PUBLISHED` | Public-safe, verified immutable map editions and versioned manifests served by `maps-delivery` (`#190`). | `editions/<asset_id>/<edition>/<filename>`<br>`manifests/<edition>/manifest.json`<br>`manifests/history/<edition>.json`<br>`manifests/current.json` | `editions/`, `manifests/<edition>/`, and `manifests/history/` are **immutable** (`PutObject` with `If-None-Match: *` and `x-amz-meta-sha256`). Only `manifests/current.json` is mutable via conditional `If-Match: <etag>`. |
| **`map-restricted`** | `RESTRICTED` | Steward-only restricted originals (e.g., CCS bathymetry/eelgrass deliveries), working derivatives, and operational backups. Never attached to `maps-delivery` or public builders. | `originals/<dataset_id>/<edition>/<filename>`<br>`working/<dataset_id>/<edition>/<filename>`<br>`backups/<service>/<timestamp>/<filename>` | Permanent archival; zero lifecycle auto-expiry, zero CORS, zero public exposure. |

### Key Segment Validation Rules (`maps/storage/keys.py`)

All object keys are validated before any S3 or filesystem operation:
- `asset_id` / `dataset_id`: `^[a-z0-9][a-z0-9._-]{1,80}$` (no `..`; matches the `#191` manifest contract).
- `edition`: `^\d{4}-\d{2}-\d{2}\.\d+$` (with valid ISO calendar date).
- `build_id`: `^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}$` (no `..`).
- `filename`: `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$` (rejects `..`, `/`, `\`, `%`, NUL, control characters, and dotfiles).
- Cross-zone keys (e.g., `builds/...` or `originals/...` addressed against `map-published`) are rejected by `validate_key_for_zone()` before signing any HTTP request.
- Immutability guard: `ScopedObjectStore.put_immutable()` rejects mutable keys (`manifests/current.json`), computes `x-amz-meta-sha256`, sends `If-None-Match: *`, and raises `PreconditionFailedError` (HTTP `412`) if the edition object already exists.
- Atomic pointer guard: `switch_manifest_pointer()` verifies that every hosted asset in the target edition exists with matching `size_bytes` and SHA-256 before updating `manifests/current.json` with conditional `If-Match: <current_etag>` (preventing lost updates or stale rollbacks).

---

## 3. Scoped Credentials, Access Matrix & Rotation Procedure

Railway Storage Buckets are **always private** (anonymous access is unsupported and rejected with HTTP `403 AccessDenied`) and issue distinct per-bucket, per-environment (`development`, `staging`, `production`) credentials.

### Access Matrix

| Principal Role | Credentials Attached | `map-candidates` | `map-published` | `map-restricted` |
| --- | --- | --- | --- | --- |
| **`delivery`** (`maps-delivery`) | `${{map-published.READ_ONLY_ACCESS_KEY_ID}}` + `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}` | **DENIED** (env startup fail-fast + S3 `403`) | **`HeadObject`, `GetObject` ONLY** (`PUT`/`DELETE` denied at client & S3 `403`; `ListBucket` denied by `ScopedObjectStore(role=DELIVERY)` & `#190` HTTP delivery router; Railway's native `READ_ONLY_*` key permits S3 `ListObjectsV2` on public `map-published` only, while denying all access to `map-candidates` and `map-restricted` with S3 `403`) | **DENIED** (env startup fail-fast + S3 `403`) |
| **`builder`** (`#192` job) | `map-candidates` R/W + `map-published` R/W (`ACCESS_KEY_ID` / `SECRET_ACCESS_KEY`) | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `List` (retention `Delete` requires explicit opt-in) | **DENIED** (env startup fail-fast + S3 `403`) |
| **`steward`** (authorized CLI) | Explicit steward shell credentials (`MAPS_*`) | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `Delete`, `List` |
| **`anonymous`** (unauthenticated internet) | None | **DENIED** (`403 AccessDenied`) | **DENIED** (`403 AccessDenied`) | **DENIED** (`403 AccessDenied`) |

### Defense-in-Depth Startup Guardrails (`maps/storage/policy.py`)

- `TopologyConfig.for_delivery_from_env()` **fails fast** (`StorageConfigurationError`) if **any** `MAPS_CANDIDATES_*` or `MAPS_RESTRICTED_*` variable is present in the environment (even blank/whitespace), if only read-write fallback credentials (`ACCESS_KEY_ID`/`SECRET_ACCESS_KEY`) or unpaired credentials are provided, if endpoint URLs include userinfo/path/query/fragment, or if angle-bracket placeholders from `deploy/railway/maps/env.example` remain unsubstituted.
- `TopologyConfig.for_builder_from_env()` **fails fast** if **any** `MAPS_RESTRICTED_*` variable is present (even blank/whitespace) or if `MAPS_CANDIDATES_BUCKET == MAPS_PUBLISHED_BUCKET`.
- `BucketConfig.__repr__()`, `S3V4Client.__repr__()`, and `StorageError` automatically scrub credentials (including Railway Tigris `tid_`/`tsec_` key prefixes and JSON/dict assignments), `Authorization` headers (`AWS4-HMAC-SHA256`, `Bearer`, `Basic`), `Signature`/`Credential`, URL userinfo, and local user paths via `redact_secrets()`.

### Enabling Read-Only Credentials on `map-published`

Railway populates `READ_ONLY_ACCESS_KEY_ID` and `READ_ONLY_SECRET_ACCESS_KEY` on `map-published` once read-only credentials are minted via Railway GraphQL (`bucketCredentialsReset(..., readOnly: true)`) or the Railway dashboard (**`map-published` → Credentials → Add read-only credentials**):
1. Provision the three buckets (`map-candidates`, `map-published`, `map-restricted`) in region `iad` with lifecycle expiry rules **only** on `map-candidates` (`builds/` 14 days, `tmp/` 3 days).
2. Enable native read-only credentials on `map-published` (**completed on `production` `2026-12-16T00:52:29.685Z`**; read-only credentials are intentionally **not** created on `map-candidates` or `map-restricted`).
3. Deploy `maps-delivery` (`#190`) referencing `${{map-published.READ_ONLY_ACCESS_KEY_ID}}` and `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}` (as declared in `deploy/railway/maps/.railway/railway.ts`).

### Independent Credential Rotation Procedure

Read-write credentials and read-only credentials on `map-published` rotate **independently**, so rotating a builder or steward key never interrupts public map reads, and rotating a delivery key never affects candidate staging:

1. **Rotate `map-published` Read-Only Credentials (`maps-delivery`):**
   - In the Railway dashboard under **`map-published` → Credentials**, regenerate **Read-Only Credentials**.
   - Railway immediately invalidates the previous `READ_ONLY_*` keypair and updates `${{map-published.READ_ONLY_*}}` variable references, triggering an automatic redeploy of `maps-delivery`.
   - Wait for `/healthz` to return `200 OK` on the new replica, then run a signed-out `HEAD` and byte-range `GET` (`206`) check against `maps-delivery`.
   - Confirm the retired key returns HTTP `403 InvalidAccessKeyId` against S3.
2. **Rotate `map-candidates`, `map-published` (R/W), or `map-restricted` Credentials:**
   - Pause scheduled builder runs (`#192`) if rotating builder keys.
   - Run `railway bucket credentials --reset` targeting the specific bucket and environment (or regenerate R/W keys in the Railway dashboard).
   - Confirm dependent builder services redeploy with updated `${{<bucket>.ACCESS_KEY_ID}}` / `${{<bucket>.SECRET_ACCESS_KEY}}`, verify a candidate upload + immutable check, and confirm the old key fails with `403`.
3. **Verify Anonymous Access Denial (Live Bucket Smoke Check after Provisioning):**
   ```bash
   # All anonymous listing, read, and write calls MUST return HTTP 403 AccessDenied
   curl -sS -o /dev/null -w "anon-list: %{http_code}\n" \
     "https://${MAPS_PUBLISHED_BUCKET:?}.${MAPS_PUBLISHED_ENDPOINT#https://}/?list-type=2"
   curl -sS -X PUT --data "unauth" -o /dev/null -w "anon-put: %{http_code}\n" \
     "https://${MAPS_PUBLISHED_BUCKET:?}.${MAPS_PUBLISHED_ENDPOINT#https://}/editions/test/2026-12-15.1/probe.bin"
   ```

---

## 4. Retention & Lifecycle Policies

| Zone | Policy Rule | Mechanism | Floor / Protections |
| --- | --- | --- | --- |
| **`map-candidates`** | Expire `builds/` after **14 days**; expire `tmp/` after **3 days**. | Railway bucket `expiryRules` in `deploy/railway/maps/.railway/railway.ts`. | Lifecycle rules are evaluated by Railway once daily at **midnight UTC**; failed build reports remain inspectable for up to 14 days. |
| **`map-published`** | Retain active edition + **at least 3 newest verified editions** + all pinned/protected editions indefinitely. | Explicit pruning via `maps.storage.select_prunable_editions()` (`RetentionPolicy(min_published_editions=3)`). | **No automatic bucket expiry.** `select_prunable_editions()` sorts chronologically (`YYYY-MM-DD.N` numeric revision) and **never** prunes `active_edition` (even after rollback to an older release), `protected_editions`, or the newest `min_published_editions`. |
| **`map-restricted`** | Permanent Town archival retention. | Steward-managed only; zero lifecycle rules. | Maintain independent off-Railway Town archival copies of irreplaceable restricted originals (e.g., CCS surveys). |

---

## 5. Disaster Recovery, Platform Limitations & Isolated Restore Drill

### Railway Object Storage Platform Limitations

Operators must account for three verified Railway Storage Bucket limitations:
1. **No S3 Object Versioning:** Immutability is enforced by never overwriting versioned keys (`editions/...`, `manifests/<edition>/manifest.json`) via `If-None-Match: *`.
2. **No S3 Object Lock (WORM):** Public delivery cannot mutate objects because `maps-delivery` holds only `READ_ONLY_*` credentials, and builder retention cleanup requires explicit `allow_retention_delete=True` opt-in after verifying `select_prunable_editions()`.
3. **No Automated Bucket Backups / Snapshots:** Railway provides only a **52-hour restore window** in the project Activity feed for an accidentally *deleted bucket*. Recovery therefore relies on (a) immutable retained prior editions in `map-published`, (b) reproducible tile rebuilds from pinned upstream sources, and (c) off-Railway Town archival storage for irreplaceable `map-restricted` originals.

### GA Pre-Launch Recovery & Rollback Procedures

1. **Isolated Edition Restore (Read-Only, Zero Impact on Live Pointer):**
   - Restores a historical edition (manifest + all `delivery_mode: "hosted"` assets) into an empty isolated local directory, verifying exact byte length and SHA-256 for every restored file and proving `manifests/current.json` (edition + ETag) did not change.
   - Direct-access provider assets (`delivery_mode: "direct"`, e.g., `imagery.aerial`) are recorded in `skipped_direct_assets` and never fetched from Railway storage.
   - Runs cleanly with read-only `PrincipalRole.DELIVERY` credentials, making live-bucket mutation impossible during inspection.
   ```bash
   python3.12 -B -c '
   from pathlib import Path
   from maps.storage import (
       BucketZone, PrincipalRole, S3V4Client, ScopedObjectStore,
       TopologyConfig, restore_edition_isolated,
   )
   cfg = TopologyConfig.for_delivery_from_env().get_bucket(BucketZone.PUBLISHED)
   store = ScopedObjectStore(S3V4Client(cfg), role=PrincipalRole.DELIVERY, zone=BucketZone.PUBLISHED)
   report = restore_edition_isolated(store, "2026-12-14.1", Path("/tmp/restore-2026-12-14.1"))
   print(report.to_dict())
   '
   ```
2. **Verified Atomic Rollback (`switch_manifest_pointer`):**
   - Satisfies all three Town CI/CD automatic/operator recovery invariants: verifies target edition manifest + every hosted asset's size and SHA-256 before writing, and guards `manifests/current.json` with `If-Match: <expected_etag>` so a concurrent release cannot be silently overwritten.
   - If the target edition has any missing or corrupt asset, `switch_manifest_pointer()` fails before mutating `manifests/current.json`.

### Measured Local Isolated Restore Drill Evidence (`LocalS3V4Server`)

Executed via `python3.12 -B -m unittest discover -s tests/maps -v` (`LiveLocalS3IntegrationTests.test_isolated_edition_restore_corrupt_detection_rollback_and_fixture_cost`) and standalone isolated drill against `LocalS3V4Server` (with real AWS4-HMAC-SHA256 signing and per-bucket ACL enforcement across all three buckets):

| Drill Verification Metric | Measured Result |
| --- | --- |
| Active edition before & after restore | `2026-12-15.1` → `2026-12-15.1` (`current_pointer_unchanged: true`) |
| `manifests/current.json` ETag before & after | `"9860f2783100b8f460b83cc3c65954c5d123baf16b3a35deb54c4518848e02b6"` (identical) |
| Historical edition restored in isolation | `2026-12-14.1` (`manifests/2026-12-14.1/manifest.json` + 2 hosted PMTiles fixtures) |
| Restored hosted assets verified (bytes & SHA-256) | `basemap.global` (`16,395 B`), `basemap.nautical` (`32,781 B`); `verified_checksums: 2` |
| Direct-access assets safely skipped | `imagery.aerial` (`delivery_mode: "direct"`, `redistribution: "prohibited"`) |
| Total isolated restore bytes written | `50,383 B` (manifest `1,207 B` + hosted assets `49,176 B`) |
| Corrupt checksum injection drill (`2026-12-13.1`) | Raised `StorageError` and unlinked partial corrupt file |
| Conditional rollback drill (`2026-12-15.1` → `2026-12-14.1`) | Stale ETag rejected (`412 PreconditionFailedError`); matching ETag switched cleanly (`verified_assets: 2`) |
| Anonymous HTTP access (`GET`/`HEAD`/`PUT`/`DELETE`/`LIST`) across all 3 buckets | **15/15 returned HTTP `403 AccessDenied`** XML |
| Credential rotation drill (`delivery` key rotated live) | Retired key immediately rejected (`403 InvalidAccessKeyId`); new key succeeded; `builder` unaffected |

---

## 6. Live Railway Provisioning & Verification Evidence (`2026-12-16`)

Executed under Owner Decisions **Q1a** & **Q3a** (`2026-12-16`) against Railway project `data-catalog` (`fc8ed281-ca3d-4d88-bb30-27974c2c5df2`), environment `production` (`d0c1bbbd-6563-4211-8eec-a29b9abdec84`), using pure-stdlib `maps.storage` (`S3V4Client`, `ScopedObjectStore`, `restore_edition_isolated`, `switch_manifest_pointer`, `fixture_cost_report`). All S3 credentials were fetched strictly in memory via `bucketS3Credentials` and never logged, written to disk, or committed.

### Provisioned Railway Object Storage Topology (Non-Secret Metadata)

| Display Name | Railway Bucket ID | Globally Unique S3 Bucket Name | Endpoint & URL Style | Region (`env` / S3) | Lifecycle `expiryRules` | Native Credentials |
| --- | --- | --- | --- | --- | --- | --- |
| **`map-candidates`** | `7056bf9c-370f-48f9-8fc5-6ef738a7ba19` | `map-candidates-ym4ace3fl` | `https://t3.storageapi.dev` (`virtual-host`) | `iad` / `auto` | `expire-builds-14d` (`builds/`, 14d)<br>`expire-tmp-3d` (`tmp/`, 3d) | Read-Write only |
| **`map-published`** | `fe2d62e1-4011-4deb-8de5-f5789db64e4a` | `map-published-qo46kkfkhwu` | `https://t3.storageapi.dev` (`virtual-host`) | `iad` / `auto` | None (retention managed by `select_prunable_editions()`) | Read-Write + **Read-Only** (`createdAt: 2026-12-16T00:52:29.685Z`) |
| **`map-restricted`** | `29300563-ec57-4828-9b0b-9026ca0f46e8` | `map-restricted-0s-zohmvf6` | `https://t3.storageapi.dev` (`virtual-host`) | `iad` / `auto` | None (permanent Town archival) | Read-Write only |

- **Environment Patch Commit:** `commitChanges/d0c1bbbd-6563-4211-8eec-a29b9abdec84/d124a1b5-5d5f-4e79-890b-25d045a9faf8`.
- **Untouched Existing Infrastructure Verified:** `catalog-candidates` (`019bcc9e-c862-424c-9dba-60b4c28316ae`, region `iad`, `3` objects, `5,956,932 B`, `isAccessSuspended: false`) and PR `#179` cron services (`forecast-monitor` `af25eb1d-f558-47de-8b52-11a9679f5762`, `catalog-health` `8889da48-f4ae-4d95-8c66-a7250c1adeb1`, `forecast-refresh` `1d67ec1f-9f68-4a29-ad12-44ebbf3ff533`) were untouched before and after provisioning.

### Live 4-Principal × 3-Bucket Access, Immutability & Anonymous-Denial Results

| Principal / Credential Set | `map-candidates` | `map-published` | `map-restricted` |
| --- | --- | --- | --- |
| **`builder` (`map-candidates` R/W + `map-published` R/W)** | `PUT`, `HEAD`, `GET`, `LIST`, `DELETE` → **`200`/`204`** (`builds/verify-189/*`, `x-amz-meta-sha256` verified) | `put_immutable` (`2026-12-14.1`, `2026-12-15.1`), `switch_manifest_pointer` (`current.json`) → **`200`**;<br>duplicate `put_immutable` (`If-None-Match: *`) → **`412 PreconditionFailed`**;<br>stale pointer `If-Match` → **`412 PreconditionFailed`** | `GET`, `LIST`, `PUT` (using both `map-candidates` R/W and `map-published` R/W) → **`403 AccessDenied`** (6/6) |
| **`delivery` (`map-published` native `READ_ONLY_*`)** | Raw `GET`, `LIST`, `HEAD`, `PUT` → **`403 AccessDenied`** | `HEAD` → **`200`** (`16,384 B`);<br>full `GET` → **`200`** (exact SHA-256);<br>`open_range(0, 1023)` → **`206 Partial Content`** (`bytes 0-1023/16384`, `1,024 B`);<br>`If-None-Match` → **`304 NotModified`**;<br>out-of-range → **`416 RangeNotSatisfiable`**;<br>raw `PUT` & `DELETE` → **`403 AccessDenied`**;<br>`ScopedObjectStore(DELIVERY).list_objects()` → client **`403 AccessDenied`** (Railway native `READ_ONLY_*` permits S3 `ListObjectsV2` on public `map-published` only; `#190` HTTP delivery router denies listing) | Raw `GET`, `LIST`, `HEAD`, `PUT` → **`403 AccessDenied`** |
| **`steward` (`map-restricted` R/W)** | Scoped to steward zone only | Scoped to steward zone only | `PUT`, `HEAD`, `GET`, `DELETE`, `LIST` (`originals/fixture.restricted/2026-12-14.1/isolation-marker.txt`, `75 B`) → **`200`/`204`** |
| **`anonymous` (unauthenticated HTTPS, zero `Authorization`)** | `GET /?list-type=2`, `GET`, `PUT` → **`403 AccessDenied`** (3/3) | `GET /?list-type=2`, `GET`, `PUT` → **`403 AccessDenied`** (3/3) | `GET /?list-type=2`, `GET`, `PUT` → **`403 AccessDenied`** (3/3) |

### Live Isolated Earlier-Edition Restore Drill (`map-published` via Read-Only Delivery Credentials)

Executed `restore_edition_isolated(pub_delivery, "2026-12-14.1", isolated_temp_dir)` directly against live Railway bucket `map-published-qo46kkfkhwu`:

| Live Restore Drill Metric | Verified Result |
| --- | --- |
| Live active edition before & after restore | `2026-12-15.1` → `2026-12-15.1` (`current_pointer_unchanged: true`) |
| Live `manifests/current.json` ETag before & after | `"2aa0002992b04eb0f881cf24d7a1abd7"` (identical, `309 B`) |
| Restored manifest (`manifests/2026-12-14.1/manifest.json`) | `1,861 B`, SHA-256 `fd10d7623b1b9315c0666fa031449a9de0c07a0db5d9c66eb83c75e64fa91dfe` |
| Restored hosted asset (`editions/fixture.storage/2026-12-14.1/fixture.bin`) | `16,384 B`, SHA-256 `feffadf24304f82e2ab6e512271d3f78081033641b34e0afa4dadb3b26f9cae6` (`verified_checksums: 1`) |
| Direct-access provider asset skipped | `imagery.aerial` (`delivery_mode: "direct"`, `redistribution: "prohibited"`) |
| Total isolated restore bytes written | `18,245 B` (`1,861 B` manifest + `16,384 B` hosted fixture) |

### Post-Verification Live Bucket State & Retained Verification Keys

- **`map-candidates-ym4ace3fl`**: Peak verification fixture `2` objects / `8,256 B` (`bucketInstanceDetails` before cleanup: `objectCount: 2, sizeBytes: 8256`). Temporary `builds/verify-189/*` objects deleted cleanly; strongly consistent S3 `ListObjectsV2` verified **`0` objects remaining**.
- **`map-restricted-0s-zohmvf6`**: Peak synthetic non-sensitive isolation marker `1` object / `75 B` (`bucketInstanceDetails` before cleanup: `objectCount: 1, sizeBytes: 75`). Temporary marker deleted cleanly; strongly consistent S3 `ListObjectsV2` verified **`0` objects remaining**.
- **`map-published-qo46kkfkhwu`**: `5` public verification fixture objects (`44,991 B`, `bucketInstanceDetails`: `objectCount: 5, sizeBytes: 44991`) retained for `#190` delivery service and independent reviewer verification:
  - `editions/fixture.storage/2026-12-14.1/fixture.bin` (`16,384 B`, ETag `"50b880553b1d2f87922fc93d73b54ad7"`)
  - `editions/fixture.storage/2026-12-15.1/fixture.bin` (`24,576 B`, ETag `"94befc57cf1f1382c784e3e20239758f"`)
  - `manifests/2026-12-14.1/manifest.json` (`1,861 B`, ETag `"f744340f5190aa2685f78c895457a6ae"`)
  - `manifests/2026-12-15.1/manifest.json` (`1,861 B`, ETag `"fef4780de720774f2178b7e8fe4a37a3"`)
  - `manifests/current.json` (`309 B`, ETag `"2aa0002992b04eb0f881cf24d7a1abd7"`, active edition `2026-12-15.1`)
- **Platform Telemetry Note:** Railway's `bucketInstanceDetails` stats counter updates asynchronously behind Tigris metering and can briefly display pre-deletion counts immediately after `DeleteObject`, while S3 `ListObjectsV2` reflects deletions immediately.
- **Live Tigris Client Hardening (`maps/storage/s3v4.py`):** Live testing against `https://t3.storageapi.dev` surfaced occasional transient TCP/TLS timeouts during rapid bursts of single-shot connections. `S3V4Client` now sends hop-by-hop `Connection: close` (outside SigV4 `SignedHeaders`) and performs bounded exponential-backoff retries (`max_retries=2`) on transient connect/transport/`429`/`5xx` failures for safe/idempotent requests, while never retrying `4xx` responses or conditional writes (`If-Match` / `If-None-Match`) after transmission.

---

## 7. Storage & Transfer Cost Model (Railway Dec 2026 Rates)

### Official Unit Rates (`maps/storage/cost.py`, `BYTES_PER_GB = 1_000_000_000`)

| Cost Component | Official Railway Rate | Billing Rule & Applicability |
| --- | ---: | --- |
| **Bucket Storage** (`map-candidates` + `map-published` + `map-restricted`) | **`$0.015 / GB-month`** | Daily average rounded **up** (`math.ceil`) to whole GB-month (`2.09 GB → 3 GB-mo`). |
| **S3 API Operations** (`HEAD`, `GET`, `PUT`, `DELETE`, `LIST`) | **`$0.00 / million`** | Unlimited free S3 API calls on Railway Storage Buckets. |
| **Bucket Egress** (bucket → service or internet) | **`$0.00 / GB`** | Unlimited free egress from Railway Storage Buckets. |
| **Railway Service Public Egress** (builder uploads + `maps-delivery` proxy) | **`$0.05 / GB`** | Applies to Railway builder uploads (buckets sit on public network) and `maps-delivery` responses to browsers. |
| **Service Compute — RAM / CPU** | **`$10 / GB-mo` · `$20 / vCPU-mo`** | `maps-delivery` baseline `0.25 GB RAM` + `0.05 avg vCPU` = `$3.50 / mo`. |
| **Railway Pro Plan Included Credit** | **`$20.00 / month`** | Shared across the Town Railway workspace. |

### Measured Live Railway Fixture Storage & Transfer Cost (`fixture_cost_report`)

Measured directly from the live 3-bucket Railway verification run (`bucketInstanceDetails` peak bytes before temporary cleanup: `2` published editions + `1` candidate build + `1` restricted marker):

| Live Fixture Metric | Measured Bytes | Decimal GB | Exact Cost (USD) | Railway Billed Cost (USD) |
| --- | ---: | ---: | ---: | ---: |
| `map-published` stored (`5` objects) | `44,991 B` | `0.000044991` | — | — |
| `map-candidates` peak stored (`2` objects; cleaned to `0`) | `8,256 B` | `0.000008256` | — | — |
| `map-restricted` peak stored (`1` marker; cleaned to `0`) | `75 B` | `0.000000075` | — | — |
| **Total live fixture storage (peak)** | **`53,322 B`** | **`0.000053322`** | **`$0.0000008 / mo`** | **`$0.015 / mo`** (`1 GB-mo` floor) |
| Builder / steward upload transfer | `53,322 B` | `0.000053322` | `$0.0000027` | `$0.0000027` |
| Bucket egress (verification reads + range + restore) | `44,229 B` | `0.000044229` | `$0.0000000` | `$0.0000000` |
| Delivery service proxy egress (if proxied) | `44,229 B` | `0.000044229` | `$0.0000022` | `$0.0000022` |
| **Live fixture storage + transfer subtotal** | — | — | **`$0.0000057`** | **`$0.015005`** |

*(The local `LocalS3V4Server` regression test drill in `tests/maps/test_storage.py` separately measures `149,195 B` stored / `52,192 B` served = `$0.015010` billed.)*

### Projected Monthly Cost Scenarios (`python3.12 -B -m maps.storage.cost`)

| Scenario | Stored (GB) | Billed (GB-mo) | Storage | Upload Egress | Delivery Egress (Range) | Compute | Total ($/mo) | Without Ranges ($/mo) | Range Egress Savings |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `v5_1_nautical_baseline` (10k sessions, 2.5 MB/session vs 334 MB full) | 2.09 | 3 | $0.045 | $0.034 | $1.250 | $3.50 | **$4.83** | $170.58 | **99.25%** |
| `v5_4_low` (5k sessions, 3.0 MB/session vs 450 MB full) | 3.00 | 3 | $0.045 | $0.075 | $0.750 | $3.51 | **$4.38** | $116.13 | **99.33%** |
| `v5_4_moderate` (25k sessions, 3.0 MB/session vs 450 MB full) | 3.50 | 4 | $0.060 | $0.150 | $3.750 | $3.72 | **$7.68** | $566.43 | **99.33%** |
| `v5_4_storm_peak` (100k sessions, 3.0 MB/session vs 450 MB full) | 4.00 | 4 | $0.060 | $0.300 | $15.000 | $5.35 | **$20.71** | $2,255.71 | **99.33%** |

- **HTTP Range Partial-Read Impact:** Serving PMTiles via HTTP `206 Partial Content` (`#190`) eliminates **>99.2%** of delivery egress compared to full-archive downloads (`$1.25/mo` vs `$167.00/mo` at V5.1 baseline).
- **CDN / Presigned-URL Offload Trigger:** If sustained monthly `maps-delivery` public egress exceeds **`100 GB / month`** (`> $5.00/mo` in proxy egress, e.g., recurring storm peaks), place Cloudflare CDN caching in front of immutable `/v1/maps/editions/*` URLs (`Cache-Control: public, max-age=31536000, immutable`) or evaluate short-lived S3 presigned redirects so browser range reads draw from Railway's `$0.00/GB` bucket egress directly.

---

## 8. Known Limitations, Ownership & Verification Checklist

### Known Limitations
1. **Multi-Partial IaC Coordination with PR `#179`:** `deploy/railway/maps/.railway/railway.ts` exports `export const partial = "maps";` so it never proposes deleting PR `#179`'s `catalog-candidates` bucket or forecast crons. Before running `railway config apply` against the shared `data-catalog` project, ensure `deploy/railway/catalog/.railway/railway.ts` (PR `#179`) also exports `export const partial = "catalog";` (Railway prohibits mixing partial and non-partial IaC files in the same environment) or unify both configs, and always inspect `railway config plan --detailed-exit-code` first.
2. **Delivery Service (`#190`) & Automated Builder (`#192`) Scope:** This issue (`#189`) provisions and verifies the three isolated Railway Object Storage buckets and scoped credentials. The public HTTP Range/CORS delivery service (`maps-delivery`) is deployed in `#190`, and scheduled build/publish automation is deployed in `#192`.
3. **Single `production` Railway Environment:** The `data-catalog` Railway project currently operates a single environment (`production`, `d0c1bbbd-6563-4211-8eec-a29b9abdec84`); candidate isolation is enforced via the separate `map-candidates` bucket and distinct credentials rather than a separate Railway staging environment.

### Ownership

| Responsibility | Owner |
| --- | --- |
| Storage topology, billing authorization, bucket credentials & restricted archival | `@petergene` |
| Operational monitoring, nautical/forecast release approval & rollback sign-off | `@provincetown-harbormaster` |

### Provisioning & Security Verification Checklist
- [x] Owner approval recorded (`2026-12-16`, Decisions Q1a & Q3a) for live Railway bucket provisioning and estimated incremental monthly usage (`~$4.83/mo` V5.1 baseline; `~$7.68/mo` V5.4 moderate; `$20/mo` Pro credit shared across workspace).
- [x] Provisioned isolated `map-candidates`, `map-published`, and `map-restricted` buckets in Railway project `data-catalog` (`production`, region `iad`) with lifecycle expiry rules **only** on `map-candidates` (`builds/` 14d, `tmp/` 3d) and zero mutations to `catalog-candidates` or PR `#179` services.
- [x] Enabled native Read-Only credentials on `map-published` (`2026-12-16T00:52:29.685Z`) and verified live `200`/`206`/`304`/`416` reads, `412` immutability, `403` write/delete/cross-bucket denials, `403` anonymous listing/read/write denials across all three buckets, and live isolated earlier-edition restore (`2026-12-14.1`) without mutating `manifests/current.json` (`2026-12-15.1`).
- [x] Confirmed `map-restricted` holds zero objects after verification cleanup and its credentials are never referenced by `maps-delivery`, `maps-builder`, or public workflows.
- [ ] Deploy `maps-delivery` (`#190`) bound strictly to `${{map-published.READ_ONLY_*}}` and verify signed-out browser Range/CORS reads against the retained public fixture editions.
