# V5 Map Object Storage Topology, Security, Recovery & Cost Model (`#189`)

This runbook specifies the three-bucket Railway Object Storage topology, strict object key naming grammar, least-privilege scoped credentials, credential rotation, retention rules, isolated edition restoration, and cost model for the Town of Provincetown V5 map assets (`#189`).

- **Town CI/CD Standard Inspected:** `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` at commit `254d9311dbfbb85ebca122212c7dde254df65996` (approved December 15, 2026).
- **Applicable Level & Release Route:** **Level 3 · GA (Data Catalog exception)** — scoped `catalog/<issue>-<short-name>` pull requests branched from `origin/production` targeting `production`, passing all five required catalog checks (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`).
- **Active Governance Hold:** Live Railway bucket provisioning, billing activation, and IaC apply remain **on hold** pending owner authorization (Q1–Q3). All storage code, IaC definitions, isolated restore drills, and cost models in this document are verified locally against the authenticating `LocalS3V4Server` and pure-stdlib `S3V4Client` without mutating live Railway or GitHub resources.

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
| **`delivery`** (`maps-delivery`) | `${{map-published.READ_ONLY_ACCESS_KEY_ID}}` + `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}` | **DENIED** (env startup fail-fast + S3 `403`) | **`HeadObject`, `GetObject` ONLY** (write/delete/list denied at client & S3 `403`) | **DENIED** (env startup fail-fast + S3 `403`) |
| **`builder`** (`#192` job) | `map-candidates` R/W + `map-published` R/W (`ACCESS_KEY_ID` / `SECRET_ACCESS_KEY`) | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `List` (retention `Delete` requires explicit opt-in) | **DENIED** (env startup fail-fast + S3 `403`) |
| **`steward`** (authorized CLI) | Explicit steward shell credentials (`MAPS_*`) | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `Delete`, `List` | `Head`, `Get`, `Put`, `Delete`, `List` |
| **`anonymous`** (unauthenticated internet) | None | **DENIED** (`403 AccessDenied`) | **DENIED** (`403 AccessDenied`) | **DENIED** (`403 AccessDenied`) |

### Defense-in-Depth Startup Guardrails (`maps/storage/policy.py`)

- `TopologyConfig.for_delivery_from_env()` **fails fast** (`StorageConfigurationError`) if **any** `MAPS_CANDIDATES_*` or `MAPS_RESTRICTED_*` variable is present in the environment, or if angle-bracket placeholders from `deploy/railway/maps/env.example` remain unsubstituted.
- `TopologyConfig.for_builder_from_env()` **fails fast** if **any** `MAPS_RESTRICTED_*` variable is present or if `MAPS_CANDIDATES_BUCKET == MAPS_PUBLISHED_BUCKET`.
- `BucketConfig.__repr__()`, `S3V4Client.__repr__()`, and `StorageError` automatically scrub credentials, `Authorization: AWS4-HMAC-SHA256 ...`, `Signature=...`, `Credential=...`, and local user paths via `redact_secrets()`.

### One-Time Railway Dashboard Prerequisite (Read-Only Credentials)

Railway populates `READ_ONLY_ACCESS_KEY_ID` and `READ_ONLY_SECRET_ACCESS_KEY` on `map-published` only after read-only credentials are enabled once in the Railway dashboard:
1. Provision the three buckets (`map-candidates`, `map-published`, `map-restricted`) in each environment (`staging`, then `production`).
2. In the Railway dashboard, open **`map-published` → Credentials** and select **Add read-only credentials**.
3. Deploy `maps-delivery` referencing `${{map-published.READ_ONLY_ACCESS_KEY_ID}}` and `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}` (as declared in `deploy/railway/maps/.railway/railway.ts`).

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

## 6. Storage & Transfer Cost Model (Railway Dec 2026 Rates)

### Official Unit Rates (`maps/storage/cost.py`, `BYTES_PER_GB = 1_000_000_000`)

| Cost Component | Official Railway Rate | Billing Rule & Applicability |
| --- | ---: | --- |
| **Bucket Storage** (`map-candidates` + `map-published` + `map-restricted`) | **`$0.015 / GB-month`** | Daily average rounded **up** (`math.ceil`) to whole GB-month (`2.09 GB → 3 GB-mo`). |
| **S3 API Operations** (`HEAD`, `GET`, `PUT`, `DELETE`, `LIST`) | **`$0.00 / million`** | Unlimited free S3 API calls on Railway Storage Buckets. |
| **Bucket Egress** (bucket → service or internet) | **`$0.00 / GB`** | Unlimited free egress from Railway Storage Buckets. |
| **Railway Service Public Egress** (builder uploads + `maps-delivery` proxy) | **`$0.05 / GB`** | Applies to Railway builder uploads (buckets sit on public network) and `maps-delivery` responses to browsers. |
| **Service Compute — RAM / CPU** | **`$10 / GB-mo` · `$20 / vCPU-mo`** | `maps-delivery` baseline `0.25 GB RAM` + `0.05 avg vCPU` = `$3.50 / mo`. |
| **Railway Pro Plan Included Credit** | **`$20.00 / month`** | Shared across the Town Railway workspace. |

### Measured Fixture Storage & Transfer Cost (`fixture_cost_report`)

Measured directly from the local 3-bucket isolated restore drill (`2` published editions + `1` candidate artifact + `1` restricted original):

| Fixture Metric | Measured Bytes | Decimal GB | Exact Cost (USD) | Railway Billed Cost (USD) |
| --- | ---: | ---: | ---: | ---: |
| `map-published` stored | `101,067 B` | `0.000101067` | — | — |
| `map-candidates` stored | `32,768 B` | `0.000032768` | — | — |
| `map-restricted` stored | `15,360 B` | `0.000015360` | — | — |
| **Total fixture storage** | **`149,195 B`** | **`0.000149195`** | **`$0.000002 / mo`** | **`$0.015 / mo`** (`1 GB-mo` floor) |
| Builder / steward upload transfer | `149,195 B` | `0.000149195` | `$0.000007` | `$0.000007` |
| Bucket egress (restore + reads) | `52,192 B` | `0.000052192` | `$0.000000` | `$0.000000` |
| Delivery service proxy egress (if proxied) | `52,192 B` | `0.000052192` | `$0.000003` | `$0.000003` |
| **Fixture storage + transfer subtotal** | — | — | **`$0.000012`** | **`$0.015010`** |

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

## 7. Known Limitations, Ownership & Operator Approval Checklist

### Known Limitations
1. **Live Railway Provisioning Held (Q1–Q3):** Live Railway buckets (`map-candidates`, `map-published`, `map-restricted`) and `maps-delivery` have **not** yet been created in the Town's Railway workspace. All S3v4 signing, ACL denial, credential rotation, isolated restore, and cost evidence in this iteration was verified locally against `LocalS3V4Server`.
2. **Multi-Partial IaC Coordination with PR `#179`:** `deploy/railway/maps/.railway/railway.ts` exports `export const partial = "maps";` so it never proposes deleting PR `#179`'s `catalog-candidates` bucket or forecast crons. Before running `railway config apply` against the shared `data-catalog` project, ensure `deploy/railway/catalog/.railway/railway.ts` (PR `#179`) also exports `export const partial = "catalog";` (Railway prohibits mixing partial and non-partial IaC files in the same environment) or unify both configs, and always inspect `railway config plan --detailed-exit-code` first.
3. **One-Time Manual RO Credential Step:** `READ_ONLY_ACCESS_KEY_ID` / `READ_ONLY_SECRET_ACCESS_KEY` must be enabled once via the Railway dashboard on `map-published` before deploying `maps-delivery`.

### Ownership

| Responsibility | Owner |
| --- | --- |
| Storage topology, billing authorization, bucket credentials & restricted archival | `@petergene` |
| Operational monitoring, nautical/forecast release approval & rollback sign-off | `@provincetown-harbormaster` |

### Operator Approval Checklist Before Live Railway Apply
- [ ] Approve estimated incremental monthly Railway usage (`~$4.83/mo` V5.1 baseline; `~$7.68/mo` V5.4 moderate; `$20/mo` Pro credit shared across workspace).
- [ ] Confirm IaC partial coordination (`partial = "maps"` alongside `partial = "catalog"` or unified root config) and inspect `railway config plan --detailed-exit-code` in non-production `staging` first.
- [ ] Enable **Add read-only credentials** on `map-published` in `staging`, then deploy `maps-delivery` (`#190`) and execute anonymous `403` verification + isolated edition restore drill against live staging buckets before enabling `production`.
- [ ] Confirm `map-restricted` credentials are stored only in authorized steward access controls and never attached to `maps-delivery`, `maps-builder`, or GitHub Actions public workflows.
