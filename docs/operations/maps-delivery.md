# V5 Map Read-Only HTTP Range & CORS Asset Delivery Service (`#190`)

This runbook documents the standalone read-only HTTP Range and CORS delivery service (`maps-delivery`) serving immutable V5 map editions and versioned manifests from `map-published` (`#190`).

- **Town CI/CD Standard Inspected:** `Town-of-Provincetown/.github/blob/production/CI-CD-standard.md` at commit `254d9311dbfbb85ebca122212c7dde254df65996` (approved December 15, 2026).
- **Applicable Level & Release Route:** **Level 3 · GA (Data Catalog exception)** — scoped `catalog/<issue>-<short-name>` pull requests branched from `origin/production` targeting `production`, passing all five required catalog checks (`catalog-schema`, `catalog-integrity`, `catalog-geospatial`, `catalog-publication`, `catalog-build`).
- **Owner Authorization (2026-12-16, Decisions Q1a & Q3a):** Scoped `production` PR delivery (`Q1a`) and live Railway provisioning of the public read-only HTTP Range/CORS delivery service in Railway project `data-catalog` (`Q3a`) are authorized.

---

## 1. Security Posture & Zero External Runtime Dependencies

`maps-delivery` is implemented in **100% Python 3.12 stdlib** (`maps/server/` + `maps/storage/`) with zero third-party packages, zero PierKeeper runtime dependency, and strict least-privilege isolation:

1. **Mounted Exclusively on `map-published` (Read-Only):**
   - Production configuration binds ONLY `MAPS_PUBLISHED_ENDPOINT`, `MAPS_PUBLISHED_BUCKET`, `MAPS_PUBLISHED_REGION`, and native read-only bucket credentials (`${{map-published.READ_ONLY_ACCESS_KEY_ID}}` / `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}`).
   - `DeliveryConfig.from_env()` and `build_published_store_from_env()` **fail fast** (`StorageConfigurationError`) if:
     - **Any** `MAPS_CANDIDATES_*` or `MAPS_RESTRICTED_*` environment variable exists (even blank, and even in local filesystem mode).
     - `MAPS_LOCAL_PUBLISHED_DIR` is set when `MAPS_ENV=production`.
     - Read-write fallback credentials (`ACCESS_KEY_ID` / `SECRET_ACCESS_KEY`) or incomplete credential pairs are provided.
     - `PORT` is outside `1..65535` (strict ASCII digits), `MAPS_SOCKET_TIMEOUT_SECONDS` is non-finite/non-positive, or any CORS origin rule is malformed.
   - `MapsDeliveryApp.__init__()` enforces `store.role is PrincipalRole.DELIVERY` and `store.zone is BucketZone.PUBLISHED` (`HeadObject` and `GetObject` only; `PutObject`, `DeleteObject`, and `ListBucket` are blocked at both `ScopedObjectStore` and S3 IAM).
2. **Container & Runtime Hardening (`deploy/railway/maps/Dockerfile`):**
   - Runs as unprivileged `USER 65534:65534` on `python:3.12-slim` with `PYTHONDONTWRITEBYTECODE=1`, `PYTHONUNBUFFERED=1`, and `/healthz` `HEALTHCHECK`.
   - `ThreadingHTTPServer` uses socket timeouts (`MAPS_SOCKET_TIMEOUT_SECONDS=30.0`), 64 KiB constant-memory streaming from `ScopedObjectStore.open_range()` / `open_full()`, deterministic stream closure in `finally:`, and deadlock-free `SIGTERM`/`SIGINT` shutdown via a daemon shutdown thread.
   - Client disconnects (`BrokenPipeError`, `ConnectionResetError`, `EPIPE`, `ECONNRESET` — common when MapLibre or `pmtiles.js` cancels in-flight tile fetches on pan/zoom) are logged at `DEBUG` rather than `ERROR` and counted via `metrics.client_disconnects`.
   - All structured JSON logs pass through `maps.storage.redact_secrets()`.
3. **Zero PierKeeper Runtime Dependency:**
   - No PierKeeper code, URLs, credentials, or buckets are referenced at runtime. Delivery improvements beyond the PierKeeper reference include `HEAD` + `Range` (`206`/`416`), RFC 9110 `If-None-Match` (`304`) and `If-Range`, cross-origin CORS preflight and exposed Range/ETag headers without credentials, and 1-year immutable edition caching.

---

## 2. HTTP Route, Caching & Header Contract

### Public Routes

| Method(s) | Route | Storage Key (`map-published` ONLY) | `Content-Type` | `Cache-Control` |
| --- | --- | --- | --- | --- |
| `GET`, `HEAD`, `OPTIONS` | `/healthz` | *(in-memory liveness check)* | `application/json; charset=utf-8` | `no-store` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/editions/{asset_id}/{edition}/{filename}` | `editions/{asset_id}/{edition}/{filename}` | Deterministic extension map (`application/vnd.pmtiles`, `application/json`, `application/geo+json`, `image/png`, `image/webp`, `image/jpeg`, `application/vnd.mapbox-vector-tile`, `application/octet-stream`) | `public, max-age=31536000, immutable` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/manifests/{edition}/manifest.json` | `manifests/{edition}/manifest.json` | `application/json` | `public, max-age=31536000, immutable` |
| `GET`, `HEAD`, `OPTIONS` | `/v1/maps/manifests/current.json` | `manifests/current.json` | `application/json` | `public, max-age=60` |

### Standard Security & Asset Headers

- Emitted on **every** response:
  - `X-Content-Type-Options: nosniff`
  - `Referrer-Policy: strict-origin`
- Emitted on asset/manifest responses (`200`, `206`, `304`, `416`):
  - `Accept-Ranges: bytes`
  - `ETag: "<strong-opaque-tag>"` — **always a strong quoted ETag** (never `W/"..."`, because `pmtiles.js` discards weak ETags during range consistency checks).
  - `Last-Modified: <RFC 9110 IMF-fixdate>` (when present on object metadata).

### Denied Paths & Write Methods

Path security is evaluated on the **true unnormalized raw HTTP request target** (`maps/server/http_server.py` + `maps/server/paths.py`) captured directly from the request line before CPython's leading `//` reduction (`gh-87389`) or any URL decoding/normalization:

- **`403 Forbidden`** (with `Cache-Control: no-store` and **no** `Access-Control-Allow-Origin`):
  - Any NUL/ASCII control character (`< 0x20` or `0x7f`), backslash (`\`), percent sign (`%`, blocking `%2e%2e`, `%2f`, `%5c`, `%25`, `%00`), or double/multi slash (`//`, including leading `//healthz`, `////healthz`, `//v1/maps/...`).
  - Any `.` or `..` segment, `..` inside a segment, or hidden dot-prefixed segment (`._meta`, `.git`, `.env`).
  - Any forbidden storage/private segment (`candidate`, `candidates`, `map-candidates`, `restricted`, `map-restricted`, `private`, `internal`, `secrets`, `bucket`, `buckets`).
  - Any root or prefix directory listing path (`/`, `/v1`, `/v1/`, `/v1/maps`, `/v1/maps/`, `/v1/maps/editions`, `/v1/maps/editions/`, `/v1/maps/editions/{a}`, `/v1/maps/editions/{a}/`, `/v1/maps/editions/{a}/{e}`, `/v1/maps/editions/{a}/{e}/`, `/v1/maps/manifests`, `/v1/maps/manifests/`, `/v1/maps/manifests/{e}`, `/v1/maps/manifests/{e}/`).
- **`404 Not Found`**: Unknown non-forbidden routes or absent editions/manifests.
- **`405 Method Not Allowed`** (`Allow: GET, HEAD, OPTIONS`, `Cache-Control: no-store`, `Connection: close`, zero `ACAO`): Any non-`GET`/`HEAD`/`OPTIONS` method (`POST`, `PUT`, `DELETE`, `PATCH`, `TRACE`, etc.) and any non-uppercase variant (`get`, `head`, `options`, `Get`, etc. — strictly case-sensitive per RFC 9110 §9.1).
- **Hardened Parser Errors, RFC 9112 Framing & `Expect: 100-continue` Suppression (`400` / `414` / `431` / `505`):** Request lines are validated strictly against RFC 9112 §3 / §2.2 / §2.3 (`method SP request-target SP HTTP/DIGIT.DIGIT`, stripping at most one trailing CRLF/LF and rejecting empty/whitespace-only lines, bare CR, non-SP whitespace delimiters, extra/leading/trailing spaces, HTTP/0.9, and multi-digit HTTP versions). Premature `HTTP/1.1 100 Continue` responses are suppressed on `Expect: 100-continue` per RFC 9110 §10.1.1 so write methods and forbidden paths receive immediate final `405`/`403` rejections. All parser-level errors emit an `HTTP/1.1` status line, fixed sanitized JSON body `{"error": ...}` (never HTML or reflected request input), `Content-Type: application/json; charset=utf-8`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin`, `Vary: Origin` (in allowlist mode), and `Connection: close`.

---

## 3. RFC 9110 Range, Conditional & CORS Matrix

### Conditional & Byte-Range Precedence (Applied Identically to `GET` and `HEAD`)

1. **`If-None-Match` (RFC 9110 §13.1.2, evaluated before `Range`):**
   - Sole trimmed `*` matches any existing resource (`304 Not Modified`, empty body, 0 backend payload bytes read).
   - `*` inside a comma-separated list (e.g., `"wrong", *`) is rejected (`False`).
   - Quote-aware comma splitting preserves commas inside quoted tags (`"a,b", W/"c"`).
   - Weak comparison strips `W/` from either side and requires valid quoted `"..."` entity-tags (unquoted strings are rejected).
2. **`If-Range` (RFC 9110 §13.1.5, evaluated when `Range` is present):**
   - Entity-tag values use **strong comparison only** (any `W/`/`w/` prefix on either side fails and falls back to full `200 OK`).
   - HTTP-date values compare whole-second UTC timestamps against `Last-Modified`.
   - An explicit empty or whitespace-only `If-Range:` header does not satisfy the precondition and falls back to full `200 OK`.
3. **`Range` (RFC 9110 §14.1.2, strict single-range):**
   - Duplicate `Range` headers are combined with `,` per RFC 9110 §5.3 (forcing `416`).
   - Strict bounded ASCII digits (`[0-9]{0,20}`, preventing oversized integer-string parsing failures) and case-insensitive `bytes=` unit.
   - Supported valid forms returning **`206 Partial Content`** (`Content-Range: bytes <start>-<end>/<total>`, exact `Content-Length`):
     - Closed: `bytes=0-16383` (clamps `end = min(end, size - 1)` so `pmtiles.js` initial 16 KiB probes succeed cleanly on archives `< 16 KiB`).
     - Open-ended: `bytes=<start>-`.
     - Suffix: `bytes=-<suffix>` (clamps `start = max(0, size - suffix)`).
   - Rejected forms returning **`416 Range Not Satisfiable`** (`Content-Range: bytes */<total>` computed directly from `HEAD` metadata, `Content-Length: 0`, CORS headers preserved for allowed origins, 0 backend payload bytes read):
     - Multi-range (`bytes=0-10, 20-30`), zero-byte resources, `start >= size`, `start > end`, `bytes=-0`, unknown units (`items=0-5`), non-ASCII digits, oversized (>20-digit) bounds, or malformed bounds.
   - `HEAD` with valid `Range` returns `206` with exact partial `Content-Range` and `Content-Length`, empty body, and **0 backend payload bytes read**.

### CORS Policy (`maps/server/cors.py`)

| Config / Request Case | `Access-Control-Allow-Origin` | `Access-Control-Expose-Headers` | Preflight (`OPTIONS` → `204`) | `Vary` |
| --- | --- | --- | --- | --- |
| Allowed exact origin (e.g., `https://town-of-provincetown.github.io`) or port-wildcard (`http://127.0.0.1:*`, `http://localhost:*`) | `<exact Origin>` | `Accept-Ranges, Content-Length, Content-Range, ETag` | `Allow-Methods: GET, HEAD, OPTIONS`<br>`Allow-Headers: Range, If-None-Match, If-Modified-Since`<br>`Max-Age: 86400` | `Origin` |
| Disallowed / spoofed (`http://localhost.evil.com`, `https://evil.example`, `null`) or absent `Origin` | *(omitted)* | *(omitted)* | `204` without `Access-Control-*` | `Origin` |
| Explicit wildcard mode (`MAPS_ALLOWED_ORIGINS=*`) | `*` | `Accept-Ranges, Content-Length, Content-Range, ETag` | Same preflight headers with `*` | *(not required)* |
| Forbidden (`403`) or disallowed method (`405`) | *(omitted)* | *(omitted)* | `403` / `405` | `Origin` (allowlist mode) |

`Access-Control-Allow-Credentials` is **never** emitted. When `MAPS_ALLOWED_ORIGINS` is unset, `DeliveryConfig` defaults to `https://town-of-provincetown.github.io` in `production` and `https://town-of-provincetown.github.io,http://127.0.0.1:*,http://localhost:*` in non-production. The deployed Railway IaC (`deploy/railway/maps/.railway/railway.ts`) explicitly sets `MAPS_ALLOWED_ORIGINS` to the catalog's own pages, local development and PierKeeper (production, staging, development and the preview site under review). Browsers on other websites (`https://evil.example`) and spoofed hostnames (`http://localhost.evil.com`) are refused. This list controls browsers only. A script that sends no `Origin` can still download the files, so the list does not cap the cost of traffic. Set a Railway usage alert to see unusual traffic. A Railway hard limit stops every service of the workspace when it is reached.

---

## 4. Measured Local Signed-Out PMTiles v3 Partial-Read Proof

Verified locally via `python3.12 -B -W error::ResourceWarning -m deploy.railway.maps.smoke_test`, which starts an authenticating `LocalS3V4Server` (`map-published`, `map-candidates`, `map-restricted`, RO delivery principal) behind `MapsDeliveryHTTPServer`, uploads a deterministic 44-tile Provincetown Harbor PMTiles v3 archive (`editions/basemap.fixture/2026-12-15.1/provincetown.pmtiles`, 127-byte `<7sB11Q6B4iB2i` header, Hilbert curve `(12, 1249, 1519) -> 7798353`), and reads Provincetown Harbor tile `(12, 1249, 1519)` signed-out with `Origin: https://town-of-provincetown.github.io` and zero credentials:

| Metric | Measured Value | Proof Significance |
| --- | --- | --- |
| Full PMTiles v3 archive size | **722,354 bytes** (~705.4 KiB) | Multi-tile archive with deterministic incompressible payloads (`tile_compression=GZIP`). |
| Signed-out HTTP requests | **2** (`206`, `206`) | Request 1: `Range: bytes=0-16383` (127-byte header + root dir + JSON metadata); Request 2: `Range: bytes=476249-492655` (single tile blob). |
| HTTP wire bytes transferred | **32,791 bytes** (~32.0 KiB) | **95.46% bandwidth savings** vs full archive download. |
| Backend `LocalS3V4Server` bytes downloaded | **32,791 bytes** | Exact 1:1 parity with HTTP wire bytes — proves zero full-archive buffering in `MapsDeliveryApp` or `S3V4Client`. |
| `ScopedObjectStore` bytes read | **32,791 bytes** | Exact streaming slice parity; `HEAD` and `416`/`304` read **0** payload bytes. |
| Decoded tile `(12, 1249, 1519)` SHA-256 | `fd3a34a5543d7ce22ac25bc531f2806e14cbe5163492c5f2b5a417d4ab43c07e` | Exact byte-for-byte match against fixture ground truth (`16,384` decompressed bytes). |
| Strong `ETag` returned | `"458d8cab842e95bd31d92ab9bf9ff4d2466a076bfd90919f9bbcb9eeaf1aa863"` | Strong quoted ETag accepted by `pmtiles.js`; `If-None-Match` returns `304` with 0 body bytes. |
| CORS response header | `Access-Control-Allow-Origin: https://town-of-provincetown.github.io` | Verified cross-origin signed-out read; disallowed `https://evil.example` and spoofed `http://localhost.evil.com` omit `ACAO` with `Vary: Origin`. |

---

## 5. Deployment, Verification & Rollback Runbook

### Deploy (`deploy/railway/maps/.railway/railway.ts`)

1. Confirm `map-published` read-only credentials exist in Railway project `data-catalog` (`production`) — already minted in `#189` (see `docs/operations/maps-storage.md`).
2. Confirm `deploy/railway/maps/.railway/railway.ts` keeps `export const partial = "maps";` so `catalog-candidates` and PR `#179` workers are never modified.
3. Deploy `maps-delivery` from `deploy/railway/maps/Dockerfile` with `healthcheckPath: /healthz`, `MAPS_ENV=production`, `MAPS_ALLOWED_ORIGINS` from `railway.ts`, `MAPS_SOCKET_TIMEOUT_SECONDS=30.0`, and `MAPS_PUBLISHED_*` bound exclusively to `${{map-published.READ_ONLY_*}}`.
4. Run the live HTTPS smoke suite against the deployed Railway URL:
   ```bash
   python3.12 -B -W error::ResourceWarning -m deploy.railway.maps.smoke_test \
     --base-url "https://maps-delivery-production.up.railway.app" \
     --pmtiles-path "/v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles" \
     --manifest-edition "2026-12-16.1" \
     --origin "https://town-of-provincetown.github.io"
   ```

### Rollback Procedure

1. **Service Container Rollback:** In Railway (`data-catalog` → `maps-delivery` → Deployments), roll back to the previous healthy deployment. Verify `GET /healthz` returns `200 OK` and `GET` with `Range: bytes=0-126` returns `206 Partial Content`.
2. **Published Edition Rollback:** Never overwrite existing edition keys. Use `maps.storage.switch_manifest_pointer()` (conditional `If-Match`) to point `manifests/current.json` at a retained previous edition; clients pick up the rollback within `max-age=60` seconds.

---

## 6. Live Railway HTTPS Verification Record (`2026-12-16`)

Executed under Owner Decisions **Q1a** & **Q3a** (`2026-12-16`) against Railway project `data-catalog`, environment `production`. Zero credential values were logged, printed, written to disk, or committed.

### Live Railway Service Metadata (Non-Secret)

| Resource | Value / Non-Secret Identifier |
| --- | --- |
| Railway Project (`data-catalog`) | `fc8ed281-ca3d-4d88-bb30-27974c2c5df2` |
| Railway Environment (`production`) | `d0c1bbbd-6563-4211-8eec-a29b9abdec84` |
| Railway Service (`maps-delivery`) | `e5f96de3-147c-49bd-85c1-c3cfb2f974a9` |
| Railway ServiceInstance | `d3bf7390-8df7-4479-b857-bcfcfa0e3243` (`us-east4-eqdc4a`, `1` replica; initial container uploaded via CLI, `source: null`, pending GitHub repo-link once `#190` merges to `production`) |
| Public HTTPS URL / Domain ID | `https://maps-delivery-production.up.railway.app` (`95f8eb96-9152-4e6d-b156-89aac5902aa0`) |
| Active Healthy Deployment | `66a97fb9-a5b1-471d-ae03-2cc96cce1145` (`SUCCESS`, `updatedAt: 2026-12-16T03:28:45.715Z`; `DOCKERFILE` `deploy/railway/maps/Dockerfile`, start `python -B -m maps.server`, healthcheck `/healthz`; supersedes `d7226577-2a42-4d28-8299-e86f65b77bdd` and initial `479f8822-bf74-449c-b32e-0c708ac07b4e`) |
| Bound Published Bucket (`map-published`) | `fe2d62e1-4011-4deb-8de5-f5789db64e4a` (S3 bucket `map-published-qo46kkfkhwu`) |

### Live Read-Only Credential Binding & Isolation Audit

- **Unrendered Railway Variable References Verified:**
  - `MAPS_PUBLISHED_ACCESS_KEY_ID` = `${{map-published.READ_ONLY_ACCESS_KEY_ID}}`
  - `MAPS_PUBLISHED_SECRET_ACCESS_KEY` = `${{map-published.READ_ONLY_SECRET_ACCESS_KEY}}`
  - `MAPS_PUBLISHED_BUCKET` = `${{map-published.BUCKET}}` (`map-published-qo46kkfkhwu`)
  - `MAPS_PUBLISHED_ENDPOINT` = `${{map-published.ENDPOINT}}` (`https://t3.storageapi.dev`)
  - `MAPS_PUBLISHED_REGION` = `${{map-published.REGION}}` (`iad`)
  - `MAPS_S3_ADDRESSING_STYLE` = `virtual`
  - `MAPS_ENV` = `production`
  - `MAPS_ALLOWED_ORIGINS` = `https://town-of-provincetown.github.io,http://127.0.0.1:*,http://localhost:*,https://pierkeeper.com,https://staging.pierkeeper.com,https://dev.pierkeeper.com,https://web-pierkeeper-pr-862.up.railway.app`
  - `MAPS_PUBLIC_BASE_URL` = `https://maps-delivery-production.up.railway.app`
  - `MAPS_SOCKET_TIMEOUT_SECONDS` = `30.0`
- **Zero Non-Published Credentials:** `0` `MAPS_CANDIDATES_*` variables and `0` `MAPS_RESTRICTED_*` variables exist on `maps-delivery`.
- **In-Memory Credential Parity Check:** Comparing `maps-delivery` rendered `MAPS_PUBLISHED_ACCESS_KEY_ID` in memory against `bucketS3Credentials` on `map-published` (`fe2d62e1-4011-4deb-8de5-f5789db64e4a`) confirmed `matches_read_only = true`, `matches_read_write = false`, and `ro_disjoint_from_rw = true` (zero secrets printed).
- **Structured Runtime Logging Verified:** Railway `deploymentLogs` on `66a97fb9-a5b1-471d-ae03-2cc96cce1145` confirmed single-line redacted JSON ingestion with `level`, `message`, `event`, `method`, `path`, `status`, `bytes_sent`, and `elapsed_ms`, with `0` errors or tracebacks.

### Published Live Immutable Verification Fixture (`2026-12-16.1`)

| Published Object Route | Size | Content SHA-256 | Strong S3 `ETag` | `Cache-Control` |
| --- | ---: | --- | --- | --- |
| `/v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles` | `722,354 B` | `458d8cab842e95bd31d92ab9bf9ff4d2466a076bfd90919f9bbcb9eeaf1aa863` | `"cb6d9297cfd7bad42e68a9897ae281b1"` | `public, max-age=31536000, immutable` |
| `/v1/maps/manifests/2026-12-16.1/manifest.json` | `1,097 B` | `baf23660dcb232d168d892b0379ba8120abe403819a799f2dd0d6ff49eef6e03` | `"30992ed21866fb0e534737fc7ad7f776"` | `public, max-age=31536000, immutable` |
| `/v1/maps/manifests/current.json` | `319 B` | `807768b337a935e8591e89ae8ddd302dd0efb55afbd4006f8e1f87dfa293182c` | `"c42ae909ad306064c17d5d3b1f953758"` | `public, max-age=60` (`edition: 2026-12-16.1`, `previous_edition: 2026-12-15.1`) |

### Live HTTPS Smoke & Signed-Out PMTiles Partial-Read Results

Verified via `python3.12 -B -W error::ResourceWarning -m deploy.railway.maps.smoke_test --base-url https://maps-delivery-production.up.railway.app --pmtiles-path /v1/maps/editions/basemap.fixture/2026-12-16.1/provincetown.pmtiles --manifest-edition 2026-12-16.1 --origin https://town-of-provincetown.github.io` (`"ok": true`, `"mode": "live"`):

| Verification Check | Live Measured Result |
| --- | --- |
| `GET /healthz` | `200 OK`, `{"service":"maps-delivery","status":"ok"}`, `Cache-Control: no-store`, `Vary: Origin` |
| `OPTIONS` CORS Preflight (`https://town-of-provincetown.github.io`) | `204 No Content`, `ACAO: https://town-of-provincetown.github.io`, `Vary: Origin`, `Expose-Headers: Accept-Ranges, Content-Length, Content-Range, ETag` |
| `OPTIONS` Disallowed / Spoofed Origins (`https://evil.example`, `http://localhost.evil.com`) | `204 No Content`, **omitted `ACAO`**, `Vary: Origin` |
| `HEAD` & `HEAD + Range` on PMTiles | `200 OK` (`Content-Length: 722354`, strong `ETag: "cb6d9297cfd7bad42e68a9897ae281b1"`) and `206 Partial Content` |
| `GET + Range` (`206`), OOB & Multi-Range (`416`), `If-None-Match` (`304`), `If-Range` | `206` single range, `416` OOB & multi-range, `304` on strong and Railway-weakened `W/"..."` `If-None-Match`, `206` on matching strong `If-Range`, `200` full fallback on mismatched `If-Range` |
| `GET /v1/maps/manifests/current.json` & `.../2026-12-16.1/manifest.json` | `200 OK`, `application/json`, `Cache-Control: public, max-age=60` / `public, max-age=31536000, immutable`, `ACAO: https://town-of-provincetown.github.io`, `Vary: Origin, accept-encoding` |
| Denied Paths (`/` · `/v1/maps/editions/` · `/v1/maps/manifests/` · `candidates` · `restricted` · `%2e%2e` · raw `../../etc/passwd`) | **7/7 returned `403 Forbidden`** with `Cache-Control: no-store` and **zero `ACAO`** |
| Write Methods (`POST`, `PUT`, `DELETE`, `PATCH`) & Lowercase Methods (`get`, `head`, `options`) | **7/7 returned `405 Method Not Allowed`** with `Allow: GET, HEAD, OPTIONS`, `Cache-Control: no-store`, and **zero `ACAO`** |
| Protocol Hardening Live Spot-Probes (`66a97fb9-a5b1-471d-ae03-2cc96cce1145`) | 5,000-digit `Range` bounds (`bytes=0-999...`, `bytes=999...-`, `bytes=-999...`) → **`416`** (`bytes */722354`, `no-store`); leading `//v1/maps/...`, `//healthz`, `////healthz` → **`403`** (`no-store`, `Vary: Origin`, zero `ACAO`); explicit empty `If-Range:` + `Range: bytes=0-9` → full **`200 OK`** (`722,354 B` / `319 B`, no `Content-Range`); `Expect: 100-continue` on `POST /healthz` → **`405`** and `GET //healthz` → **`403`** with **zero `100 Continue`** prefix |
| Live Signed-Out PMTiles v3 Partial Read (`(12, 1249, 1519)`) | **2** HTTP `206` requests (`bytes=0-16383`, `bytes=476249-492655`), **`32,791 B`** wire transferred vs **`722,354 B`** archive (**`95.46%` savings**), strong `ETag: "cb6d9297cfd7bad42e68a9897ae281b1"`, `ACAO: https://town-of-provincetown.github.io`, decoded tile `16,384 B` SHA-256 `fd3a34a5543d7ce22ac25bc531f2806e14cbe5163492c5f2b5a417d4ab43c07e` |

### Observed Railway Edge-Proxy (`x-railway-edge`) Header Behavior

Live HTTPS probes with both `Accept-Encoding: gzip, br` and `Accept-Encoding: identity` confirmed full RFC 9110 and `pmtiles.js` compatibility behind Railway's edge proxy (`x-railway-edge`):

1. **Multi-Line `Vary` on JSON Manifests:** On `application/json` manifests (`current.json`, `2026-12-16.1/manifest.json`), Railway preserves the service's `vary: Origin` header and appends a second `vary: accept-encoding` header line (RFC 9110 §5.3 equivalent to `Vary: Origin, accept-encoding`), preventing shared-cache CORS poisoning. Callers inspecting response headers should join duplicate header lines rather than overwriting them in a single-key map (implemented in `deploy/railway/maps/smoke_test.py`).
2. **Gzip Compression & Weakened JSON `ETag`:** When a client sends `Accept-Encoding: gzip, br` for JSON manifests, Railway applies gzip compression and weakens the `ETag` to `W/"..."` per RFC 9110 §8.8.3. Sending `If-None-Match: W/"..."` back to `maps-delivery` still returns `304 Not Modified` (0 body bytes) via RFC 9110 §13.1.2 weak comparison.
3. **Uncompressed Binary PMTiles Ranges & Strong `ETag`:** On `application/vnd.pmtiles` `206 Partial Content` responses (even when `Accept-Encoding: gzip, br` is sent), Railway does **not** compress the byte range and preserves the **strong quoted `ETag`** (`"cb6d9297cfd7bad42e68a9897ae281b1"`), `Content-Range`, `Content-Length`, `Accept-Ranges: bytes`, `Cache-Control`, and `vary: Origin` required by `pmtiles.js`.
4. **Raw Dot-Segment Traversal:** Railway forwards `/v1/maps/editions/../../etc/passwd` untouched to `maps-delivery`, which rejects it with `403 Forbidden` and no `Access-Control-Allow-Origin`.
